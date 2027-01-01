"""When a message isn't clearly one of the known orders, the AI says which one was meant (Steve, Dec 31: "Rusty should be
able to read and understand basic commands then call on AI to help when it doesn't fully understand").

One small model call. It answers with a known order in Rusty's own words (which then runs with no model), a short question
for the player, or a goal to work on step by step when no ready-made job does it.
"""
from __future__ import annotations

import json
import re
from typing import Any

from .tidy import CLEAN_RE

# (an example in words the rules in crew.py take, what it does). tests/test_understand.py checks each one is taken.
KNOWN: list[tuple[str, str]] = [
    ("what should I do next?", "suggests what to do for the To Do list and milestones"),
    ("how's the milestone going?", "says what the current milestone still needs"),
    ("get me the parts for Advanced Steel Production", "a milestone's parts from the containers into the player's inventory (name any milestone; 'the current milestone' works)"),
    ("how's the wire line going?", "says how many machines making an item are working, why any stopped, and how many are in stock (name any item)"),
    ("stock of rotors", "says how many of an item are in the containers"),
    ("collect 200 wire", "takes that many of an item from any storage container on the map into the player's inventory (say an amount or none)"),
    ("collect resources from the miners", "empties the portable miners near the player and hand-mines"),
    ("put everything in storage", "the player's inventory into storage containers"),
    ("build an iron ingot line", "a simple line from an ore node to a box, for a part made from one ingredient chain: ingot, plate, rod, screw, wire, cable, copper sheet, concrete; add 'here' for the node nearest the player"),
    ("build a reinforced iron plate line", "a tower on a Pure iron node; also 'steel beam', 'versatile framework', 'automated wiring'"),
    ("build a modular frame tower from the depot", "a small tower fed from the storage containers, no ore; also 'rotor', 'reinforced iron plate', 'copper sheet', 'encased industrial beam'"),
    ("build reinforced plates here", "one Assembler next to the player with boxes to fill by hand"),
    ("expand this wire line into a cable line", "adds a machine after the end of the line by the player"),
    ("belt screws to the reinforced plate assembler", "a long belt carrying an item to an Assembler that needs it"),
    ("rebuild that line", "RISKY: takes down and rebuilds the last line Rusty built; or name the part: 'rebuild the screw line'"),
    ("rebuild this base vertical", "RISKY: takes down the ore line by the player and builds it as a tower"),
    ("rebuild the rod line on the pure iron node to be more efficient", "RISKY: rebuilds lines on Pure iron nodes to use the whole node (rod or plate, or leave the part out for all)"),
    ("tear down the screw line", "RISKY: takes down a line Rusty built"),
    ("remove the smart plating assembler", "RISKY: takes down one Assembler that stands alone with its own boxes; or 'remove the last line you built'"),
    ("clean up the machines that are not essential", "RISKY: machines and empty boxes no belt touches, listed first"),
    ("dismantle everything", "RISKY: takes down the whole map into containers"),
    ("upgrade all belts to their most efficient speed", "faster belts and lifts only where one is too slow for what it carries, whole factory"),
    ("upgrade the belts here", "every belt and lift within 100 m to the best unlocked; also 'upgrade all the belts to mk 3'"),
    ("upgrade the miners", "RISKY: Miners near the player to the best unlocked"),
    ("refill the towers with the spare modular frames, keep 900", "spare Modular Frames into the two Versatile Framework towers, keeping that many"),
    ("start making automated wiring", "sets tower 2's two Assemblers to it"),
    ("reconfigure all the factories", "looks at every line for what is stopped, too slow or unused, and lists what it would do"),
    ("help build the next elevator phase", "what the Space Elevator phase still needs, and the next towers as a plan to say yes to"),
    ("build a motor tower from the depot", "Motors from stored pipes, wire and rotors; also 'build a modular frame tower from the reinforced plates in storage'"),
    ("expand the coal plant", "says how much power there is and what more would take"),
    ("put the automated wiring in the space elevator", "hands project parts over, from the player's inventory and the containers; leave the part out for all it needs"),
    ("shut down once 1000 smart plating are in the elevator", "pauses those machines when the count is reached"),
    ("resume smart plating", "starts them again"),
    ("add walls around this floor", "walls along the floor by the player"),
    ("slab mode 3", "lays foundation slabs by the player"),
]
RISKY_RE = re.compile(r"\b(?:re-?build|tear|take down|dismantle|clear|scrap|remove|demolish|redo)\b|\bupgrade\b.*\b(?:all|every\w*|miners?)\b", re.I)
SAFE_UPGRADE_RE = re.compile(r"\bupgrade all belts to their most efficient speed\b", re.I)
# Words that turn an order round or add a second one: the rules look for key words and would miss them.
HEDGE_RE = re.compile(r"\b(?:don'?t|do not|not|never|without|except|unless|instead|but|rather|(?:and|,) then|as well|before you|"
                      r"after (?:that|you)|and (?:use|put|fill|make|build|also))\b", re.I)
# "why did you upgrade the belts?" is not an order to upgrade them.
QUESTION_RE = re.compile(r"^(?:(?:and|so|ok|okay|hey|wait),? )?(?:why|where|which|who|when|is|are|was|were|did|does|do you|has|have you|how (?:many|much|come|long|far)|"
                         r"what (?:is|are|was|were|did|does|happened|about|kind)|what's|should)\b", re.I)
# "clean out the containers": the storage rule would put the player's inventory away instead.
LOOSE_RE = re.compile(r"\b(?:clean|empty|clear) (?:out |up )?(?:all )?(?:of )?(?:the |my |our )?(?:storage )?(?:containers?|boxes)\b", re.I)
LONG = 28  # words

SYSTEM = """You are the ears of {bot}, a helper bot in the factory game Satisfactory. A player wrote a message in game chat. Work out what they want and answer with ONE JSON object and nothing else:
{{"order": "..."}}  one of the known orders below does it. Write it the way the example is written, changing only the part, amount, tier or name.
{{"ask": "..."}}  you can't tell which of two or more things they mean, or a needed detail is missing: one short plain question. Number the choices ("1) ... 2) ... Say 1 or 2."), never a question a bare "yes" leaves open.
{{"say": "..."}}  it is a question or remark you can answer from the chat below, or something {bot} can't do: one or two short sentences. If a known order would do part of it, say so and name it.
{{"free": "..."}}  a clear building or crafting job no known order does: the goal in one sentence, with what the chat below adds. {bot} then works it out step by step, which is slow, so only when nothing above fits.
An item they want to have ("I need 500 concrete", "give me the wiring") is "collect 500 concrete", not a new line, unless the chat shows there isn't enough.
Never pick an order that does something other than what was asked, and never one the player said not to do. Prefer asking to guessing. Don't invent facts about the factory.

Known orders:
{known}"""

AFTER = """You help {bot}, a helper bot in the factory game Satisfactory. A job just went wrong. From the chat below, answer with ONE JSON object and nothing else:
{{"say": "one or two short plain sentences: the likely reason and what to do about it", "order": "a known order worth trying next, or leave this out"}}
Only use what the chat says; if it doesn't show a reason, say that. Don't repeat the failed order unless something can be changed first.

Known orders:
{known}"""


def unsure(text: str) -> bool:
    """Whether the key-word rules could easily take this the wrong way."""
    if CLEAN_RE.search(text) and not re.search(r"\b(?:except|but|don'?t|unless)\b", text, re.I):
        return False  # "clean up what is not essential": the rule lists what it means and waits for a yes
    return any(r.search(text.strip()) for r in (HEDGE_RE, QUESTION_RE, LOOSE_RE)) or len(text.split()) > LONG


def risky(order: str) -> bool:
    """An order that takes things down or changes the whole factory: a guess at one waits for a yes."""
    return bool(RISKY_RE.search(order)) and not SAFE_UPGRADE_RE.search(order)


def _ask(model: Any, prompt: str, bot: str, history: list[str], last: str) -> tuple[dict[str, str], dict[str, int]]:
    known = "\n".join(f'- "{o}": {what}' for o, what in KNOWN)
    reply = model.complete([{"role": "system", "content": prompt.format(bot=bot, known=known)},
                            {"role": "user", "content": "Chat so far:\n" + ("\n".join(history) or "(nothing)") + f"\n\n{last}"}], [])
    m = re.search(r"\{.*\}", reply.content or "", re.S)
    try:
        d = json.loads(m.group(0)) if m else {}
    except json.JSONDecodeError:
        d = {}
    return ({k: v.strip() for k, v in d.items() if isinstance(v, str) and v.strip()} if isinstance(d, dict) else {}), reply.usage


def meaning(model: Any, bot: str, text: str, history: list[str]) -> tuple[dict[str, str], dict[str, int]]:
    return _ask(model, SYSTEM, bot, history, f"The message: {text}")


def after_failure(model: Any, bot: str, text: str, history: list[str]) -> tuple[dict[str, str], dict[str, int]]:
    return _ask(model, AFTER, bot, history, f"The job that failed: {text}")
