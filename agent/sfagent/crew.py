"""A crew of bot teammates that take orders from in-game chat.

The crew watches chat. A message addressed to a bot ("Rusty, build two smelters
on the iron node", "@Rusty ...", "rusty: ...") becomes that bot's next job.
"team, ..." / "bots, ..." / "everyone, ..." goes to whichever bot is free first.
"<name>, status" and "<name>, stop" are handled without starting a job.

Each job runs one Agent (see loop.py) as that bot, with its own chat model, so
different bots can even use different LLMs. Bots post a short acknowledgement
when they start and their finish summary when they're done.
"""

from __future__ import annotations

import math
import queue
from collections import deque
import re
import threading
import time
import json
from dataclasses import dataclass, field
from typing import Any, Callable

from . import ask, goals, understand, upgrade, boxfed, clear, factory, quota, tools as tools_mod, advisor, assembly, belts, extend, gate, research, storage, tidy, tower
from .gamedata import RAW_RESOURCES, RECIPES
from .lines import LineBook, built_onto, own_pieces, rebuild_line, refund_text, still_there, take_down
from .macros import build_production_line, needs_short, where
from .llm import ChatModel
from .loop import Agent, AgentResult
from .mcp_client import ToolRouter
from .patterns import PatternLibrary, build_pattern, pattern_from_recording
from .slabs import slab_mode

TEAM_WORDS = ("team", "bots", "everyone", "crew", "all")
STATUS_WORDS = {"status", "status?", "what are you doing", "what are you doing?", "report"}
STOP_WORDS = {"stop", "stop.", "cancel", "halt"}
WATCH_RE = re.compile(r"^(watch me|watch this|learn this|record me)\b", re.I)
SAVE_RE = re.compile(r"^(?:done[,.]?\s*)?(?:save (?:that|it|this) as|call (?:that|it|this)|done watching[,.]?\s*call it)\s+(.+?)[.!]?$", re.I)
SLAB_RE = re.compile(r"^(?:slab mode|foundation mode|(?:lay|build) (?:some |a few )?(?:foundation )?slabs)"
                     r"(?:[,:]?\s*(\d+))?(?:\s*slabs)?[.!]?$", re.I)
BUILD_PATTERN_RE = re.compile(r"^build (?:the |a |an |another )?(.+?)(?: again)?[.!]?$", re.I)
# "build an iron ingot line", "make a concrete line with 2 machines": straight to the macro, no model.
BUILD_LINE_RE = re.compile(r"^(?:please |can you |could you |let'?s |lets )?(?:i need(?: to (?:build|make|set up))?|we need(?: to (?:build|make))?|"
                           r"build|make|set up|put down|put|place|add|start|create|give me|get me)(?: me| us)? (?:an? |and |another |the |one |some )?"
                           r"([a-z]+(?: [a-z]+)?) (?:production )?(?:line|setup)(?: with (\d+) \w+)?"
                           r"(?: (?:over )?here| near me| nearby| close by| by me)?(?: please)?[.!?]?$", re.I)
TEARDOWN_RE = re.compile(r"^(?:please |can you |could you )?(?:tear down|take down|dismantle|remove|scrap|demolish)"
                         r"(?: this| that| the| my| your| our)?(?: ([a-z]+(?: [a-z]+)?))?(?: line| setup| factory)?[.!?]?$", re.I)
REBUILD_RE = re.compile(r"^(?:please |can you |could you )?(?:re-?build|redo|rebuild)(?: that| the| my| this| your| our)?"
                        r"(?: ([a-z]+(?: [a-z]+)?))?(?: line| setup| one| it)?(?: with (\d+) \w+)?(?: please)?[.!?]?$", re.I)


def line_product(name: str) -> str | None:
    """'iron ingot' / 'iron' / 'screw' / 'screws' / 'rod' -> a product a line can make from a node (chained)."""
    from .macros import chain_for
    n = name.strip().title()
    n = {"Screws": "Screw", "Rods": "Iron Rod", "Rod": "Iron Rod", "Plates": "Iron Plate", "Plate": "Iron Plate",
         "Iron Rods": "Iron Rod", "Iron Plates": "Iron Plate", "Ingot": "Iron Ingot", "Ingots": "Iron Ingot"}.get(n, n)
    ok = [p for p in RECIPES if chain_for(p)]
    return n if n in ok else next((p for p in ok if p.split()[0] == n and p.endswith("Ingot")), None)


@dataclass
class Order:
    bot: str | None  # None = any free bot
    text: str
    sender: str
    message_id: int
    steps: list | None = None  # an agreed advisor plan: carried out without a model
    line: dict | None = None  # build_production_line args: built straight away without a model
    think: bool = False  # not clearly a known order: the AI says what was meant first
    agreed: bool = False  # the player said yes to exactly this
    words: str = ""  # what the player typed, when the AI put it into other words


@dataclass
class BotWorker:
    name: str
    model: ChatModel
    jobs: "queue.Queue[Order]" = field(default_factory=queue.Queue)
    current: Order | None = None
    stop: threading.Event = field(default_factory=threading.Event)
    results: list[AgentResult] = field(default_factory=list)


OPEN_S = 300.0  # how long an answer without the bot's name still counts

GREETINGS = {"", "hi", "hello", "hey", "yo", "hiya", "sup", "hi there", "hello there", "hey there", "you there",
             "are you there", "you awake", "are you awake", "anyone there", "howdy", "good morning"}


def _strip_punct(s: str) -> str:
    return " ".join(s.strip().strip(",:;-!?. ").split())


def parse_order(text: str, bot_names: list[str]) -> tuple[str | None, str] | None:
    """Return (bot or None for team, order text), or None if the message isn't for the crew.
    The bot's name can be anywhere ("hi rusty", "what next, Rusty?"); a short form of 4+ letters ("rust")
    counts as the first or last word. A bare name or a greeting gives a greeting (answered with help)."""
    t = text.strip()
    names = sorted(bot_names, key=len, reverse=True)
    for who in names:  # "Rusty, ...", "@Rusty ...", "rusty: ..."
        m = re.match(rf"^@?{re.escape(who)}\b\s*[,:\-]?\s*(.*)$", t, flags=re.I | re.S)
        if m:
            return who, m.group(1).strip()
    for who in names:  # the full name anywhere else: "hi rusty", "what should we do, Rusty?"
        m = re.search(rf"(?<![A-Za-z])@?{re.escape(who)}(?![A-Za-z])", t, flags=re.I)
        if m:
            return who, _strip_punct(t[:m.start()] + " " + t[m.end():])
    for who in names:  # a short form as the first or last word: "rust what should we do?", "thanks rust"
        for k in range(len(who) - 1, 3, -1):
            short = re.escape(who[:k])
            m = (re.match(rf"^@?{short}(?![A-Za-z])\s*[,:\-]?\s*(.*)$", t, flags=re.I | re.S)
                 or re.match(rf"^(.*?)[\s,]+@?{short}\s*[?!.]*$", t, flags=re.I | re.S))
            if m:
                return who, m.group(1).strip()
    for who in TEAM_WORDS:  # team words need a comma or colon, so "all good" is just chat
        m = re.match(rf"^@?{who}\s*[,:]\s*(.*)$", t, flags=re.I | re.S)
        if m and m.group(1).strip():
            return None, m.group(1).strip()
    return None


CLEAR_RE = re.compile(r"\b(?:dismantle|tear down|take down|clear)\b.*\b(?:everything|the (?:whole )?map|all of it)\b", re.I)
FACTORY_RE = re.compile(r"\b(?:build|make|supply|rebuild|produce|need|want)\b.*\b(versatile fra\w*|steel beams?|automated wiring|"
                        r"reinforced (?:iron )?plat\w*|rips?)\b", re.I)
# "I need 200 reinforced iron plates in my inventory" fetches from storage; "build reinforced plates here" is a cell
NOT_FACTORY_RE = re.compile(r"\b(?:inventory|pockets?|storage|containers?|boxes|here)\b|\b(?:collect|fetch|grab|bring|give)\b", re.I)
EFFICIENT_RE = re.compile(r"\bpure\b.*\b(?:efficien\w*|full|whole|max\w*)|\b(?:efficien\w*|full|max\w*)\b.*\bpure\b", re.I)


def efficient_steps(call: Callable[..., dict[str, Any]], radius: float = 400.0) -> tuple[list[advisor.Step], list[str]]:
    """Each line on a Pure iron node near the player that factory.EFFICIENT can rebuild (Dec 30)."""
    me = call("get_player_state").get("positionMeters") or {"x": 0, "y": 0}
    nodes = [n for n in call("get_resource_nodes", limit=1000).get("nodes", [])
             if n.get("kind") != "deposit" and "Iron" in str(n.get("resource")) and str(n.get("purity")) == "Pure"
             and math.dist((n["x"], n["y"]), (me["x"], me["y"])) <= radius]
    steps, skipped = [], []
    for n in sorted(nodes, key=lambda n: math.dist((n["x"], n["y"]), (me["x"], me["y"]))):
        base = tower.survey(call, n["x"], n["y"], radius=20, upto="Iron Ingot")
        if not base:
            continue
        where = f"({n['x']:.0f}, {n['y']:.0f})"
        if "refuse" in base:
            skipped.append(f"Leaving the Pure node line at {where}: {base['refuse']}.")
            continue
        product = base["chain"][-1]
        if product not in factory.EFFICIENT:
            skipped.append(f"Leaving the {product} line at {where}: I only know full-node layouts for "
                           + ", ".join(factory.EFFICIENT) + ".")
            continue
        steps.append(advisor.Step(f"rebuild the {product} line at {where} as a full-node tower", "efficient",
                                  {"near": [n["x"], n["y"]], "product": product}))
    return steps, skipped


class Crew:
    def __init__(
        self,
        router: ToolRouter,
        models: dict[str, ChatModel],
        *,
        spawn_at: tuple[float, float, float] | None = None,
        agent_kwargs: dict[str, Any] | None = None,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        patterns: PatternLibrary | None = None,
        lines: LineBook | None = None,
        reconnect: Callable[[], ToolRouter] | None = None,
    ) -> None:
        self.reconnect = reconnect  # rebuilds the connection after the game restarts (re-reads the token file)
        self.patterns = patterns
        self.lines = lines if lines is not None else (LineBook(patterns.folder) if patterns is not None else None)
        self.recording: tuple[int, str] | None = None  # (recording id, bot who is watching)
        self.router = router
        self.workers = {name: BotWorker(name, m) for name, m in models.items()}
        self.spawn_at = spawn_at
        self.agent_kwargs = agent_kwargs or {}
        self.on_event = on_event or (lambda e: None)
        self.last_chat_id = 0
        self.pending: dict[str, advisor.Plan] = {}  # bot -> the plan it suggested, waiting for a yes
        self.confirm = False  # say what was understood and wait for a yes before changing anything (the crew command turns it on)
        self.words: dict[str, str] = {}  # bot -> what the player typed, for the check that the job fits it
        self.waiting: dict[str, Order] = {}  # bot -> the job it read back, waiting for that yes
        self.open: dict[str, float] = {}  # bot -> when it last asked something: a bare "yes" or "2" answers it for a while
        self.talking = ""  # the player it was asking ("" = anyone: a suggestion of its own)
        self.choices: dict[str, list[str]] = {}  # bot -> the options of the question it asked
        self.meant: dict[str, str] = {}  # bot -> the order the AI thinks was meant, waiting for a yes (it takes things down)
        self.asked: set[str] = set()  # bots waiting for the answer to a question of theirs
        self.history: deque[str] = deque(maxlen=14)  # the last chat lines, for the AI
        self._threads: list[threading.Thread] = []
        self._shutdown = threading.Event()
        self.progress = research.ProgressWatch()  # milestones and research: speaks up when something unlocks

    # ----- game helpers -----

    def _call(self, tool: str, **args) -> dict[str, Any]:
        r = self.router.call(tool, args)
        try:
            data = json.loads(r.text)
        except json.JSONDecodeError:
            data = {"text": r.text}
        if r.is_error and isinstance(data, dict):
            data.setdefault("error", r.text)
        return data

    def say(self, bot: str, text: str) -> None:
        self.history.append(f"{bot}: {text[:300]}")
        if re.search(r"\?|\bSay\b", text) and any(bot in x for x in (self.waiting, self.pending, self.meant, self.choices, self.asked)):
            self.open[bot] = time.monotonic()
        self._call("send_chat_message", sender=bot, text=text[:480])
        self.on_event({"event": "chat", "bot": bot, "text": text})

    def ensure_bots(self) -> None:
        """Spawn any bot that isn't in the world yet, near the player."""
        have = {b["name"] for b in self._call("list_bots").get("bots", [])}
        if self.spawn_at is None:
            p = self._call("get_player_state").get("positionMeters", {"x": 0, "y": 0, "z": 0})
            self.spawn_at = (p["x"], p["y"], p["z"])
        for i, name in enumerate(self.workers):
            if name not in have:
                x, y, z = self.spawn_at
                self._call("spawn_bot", name=name, x=x + 3 + 3 * i, y=y + 3, z=z)
        self.last_chat_id = self._call("get_chat_messages", since_id=0, limit=1000).get("lastId", 0)

    # ----- chat -----

    def poll(self) -> list[Order]:
        """Read new chat and turn messages addressed to the crew into orders (or answer status/stop)."""
        data = self._call("get_chat_messages", since_id=self.last_chat_id, limit=100)
        if "error" not in data and int(data.get("lastId", 0)) < self.last_chat_id:
            # The world was reloaded: the mod numbers chat afresh. Start from what is there now.
            self.last_chat_id = int(data.get("lastId", 0))
            return []
        orders = []
        for m in data.get("messages", []):
            self.last_chat_id = max(self.last_chat_id, m["id"])
            if m["sender"] in self.workers or m.get("type", "player") != "player":
                continue  # only players give orders: never bots, pop-up echoes or system lines
            order = self.handle(m)
            if order:
                orders.append(order)
        return orders

    def handle(self, m: dict[str, Any]) -> Order | None:
        """One player chat line: answer it, or turn it into a job (returned). The playtest calls this directly."""
        parsed = parse_order(m["text"], list(self.workers))
        if not parsed:
            bot = self._answers(m)  # no name, but it fits the question this player was just asked
            return self.handle({**m, "text": f"{bot}, {m['text'].strip()}"}) if bot else None
        bot, text = parsed
        low = text.lower().strip()
        targets = [bot] if bot else list(self.workers)
        known = bool(m.get("known"))  # put into Rusty's own words by the AI: run it by the rules
        if not known:
            self.history.append(f"{m['sender']}: {m['text'][:300]}")
            self.talking = m["sender"]
            for b in targets:
                self.open.pop(b, None)  # answered, or a new order
        if _strip_punct(low) in GREETINGS:
            b = bot or targets[0]
            self.say(b, f'Hi! Try: "{b}, what should I do next?", "{b}, build an iron ingot line", '
                        f'"{b}, collect resources from the miners" or "{b}, rebuild that line".')
            return None
        if low in STATUS_WORDS:
            for b in targets:
                w = self.workers[b]
                self.say(b, f"Working on: {w.current.text}" if w.current else "Free for a job.")
            return None
        if low in STOP_WORDS:
            for b in targets:
                self.workers[b].stop.set()
                self.say(b, "Stopping.")
            return None
        b = bot or targets[0]
        if not known and (self._setting(b, text) or self._read_back(b, _strip_punct(low))):
            return None
        if not known and b in self.choices:
            options = self.choices[b]
            if _strip_punct(low) in advisor.YES:  # "yes" to A or B says nothing: never pick one (Steve, Dec 31)
                self.say(b, "Which one: " + " or ".join(f"{k}) {o}" for k, o in enumerate(options, 1)) + "?")
                return None
            del self.choices[b]
            if re.search(r"\d|\b(?:first|second|third)\b", low):
                text = gate.option(text, options) or text
                low = text.lower().strip()
        if self._watch_command(b, text):
            return None
        told = ask.answer(self._call, text)  # "how's the wire line going?", "how many rotors do we have?" (Dec 31)
        if told:
            self.say(b, told)
            return None
        if not known:
            guess = self.meant.pop(b, None)
            if guess and _strip_punct(low) in advisor.YES:
                return self.handle({**m, "text": f"{b}, {guess}", "known": True})
            if guess and _strip_punct(low) in advisor.NO:
                self.say(b, "OK, I'll leave it. Tell me in other words what you'd like.")
                self.asked.add(b)
                return None
            answered = b in self.asked
            self.asked.discard(b)
            plan = self.pending.get(b)
            if not (plan and advisor.pick(text, plan) is not None) and (guess or answered or understand.unsure(text)):
                self.words[b] = text
                order = Order(b, text, m["sender"], m["id"], think=True)
                self._assign(order)
                return order
        self.words[b] = m.get("words") or text
        if self._advice(b, text, m):
            return None
        if self._teardown(bot or targets[0], text, m):
            return None
        if self._rebuild(bot or targets[0], text, m):
            return None
        if self._improve(bot or targets[0], text):
            return None
        order = Order(bot, text, m["sender"], m["id"])
        bl = BUILD_LINE_RE.match(text.strip())
        product = line_product(bl.group(1)) if bl else None
        if product:
            order.line = {"product": product, **({"machines": int(bl.group(2))} if bl.group(2) else {}),
                          **({"here": True} if re.search(r"\b(?:here|near me|nearby|close by|by me)\b", text, re.I) else {})}
        if known and understand.risky(text) and not order.line:  # no rule took it: never work out a teardown step by step
            self.say(b, f"I don't know a line like that that I built, so I'm leaving everything standing ({text}).")
            return None
        order.think = not (known or order.line or SLAB_RE.match(text.strip()) or self._pattern_for(text))
        self._assign(order)
        return order

    def _understand(self, w: BotWorker, order: Order) -> AgentResult | None:
        """What the player meant, by one small AI call. None: no ready-made job does it, so work it out step by step."""
        try:
            d, usage = understand.meaning(w.model, w.name, order.text, list(self.history)[:-1])
        except Exception as e:
            self.on_event({"event": "status", "text": f"understanding failed: {type(e).__name__}"})
            return None
        done = AgentResult(True, True, "", 1, 0, usage)
        if d.get("order"):
            if understand.risky(d["order"]) and not self.confirm:  # never act on a guess that takes things down
                self.pending.pop(w.name, None)
                self.meant[w.name] = d["order"]
                self.say(w.name, f"Do you mean \"{d['order']}\"? Say \"{w.name}, yes\" or tell me what you'd like instead.")
                return done
            w.current = None
            self.handle({"id": order.message_id, "sender": order.sender, "text": f"{w.name}, {d['order']}", "known": True,
                         "words": order.text})
            return done
        if d.get("ask"):
            self.asked.add(w.name)
            if options := gate.choices(d["ask"]):
                self.choices[w.name] = options
        if d.get("ask") or d.get("say"):
            self.say(w.name, d.get("ask") or d["say"])
            return done
        if d.get("free"):
            order.text = d["free"]
        if self.confirm and not order.agreed:  # step by step it may build anything: read it back first
            order.think = False
            self._hold(w.name, order, f"I'll work this out step by step: {order.text}. Go? Say \"{w.name}, yes\" or \"{w.name}, no\".")
            return done
        return None

    def _second_look(self, w: BotWorker, order: Order) -> None:
        """A ready-made job went wrong: the AI reads what it said and suggests what to do. Nothing starts without a yes."""
        try:
            d, _ = understand.after_failure(w.model, w.name, order.text, list(self.history))
        except Exception:
            return
        if d.get("say"):
            text = d["say"]
            if d.get("order") and w.name not in self.pending:
                self.meant[w.name] = d["order"]
                text += f" Shall I do \"{d['order']}\"? Say \"{w.name}, yes\"."
            self.say(w.name, text)

    def _rebuild(self, bot: str, text: str, m: dict[str, Any]) -> bool:
        """'rebuild that line': suggest taking down the nearest line a bot built and building it again; wait for a yes."""
        r = REBUILD_RE.match(text.strip())
        if not r or tower.REBUILD_RE.search(text):  # "rebuild this base vertical" is a tower, not the flat line again
            return False
        name = re.sub(r"\s+(line|setup|one)$", "", r.group(1) or "", flags=re.I)
        product = line_product(name) if name else None
        me = self._call("get_player_state").get("positionMeters", {"x": 0, "y": 0})
        near = self.lines.latest(me["x"], me["y"], within_m=100) if self.lines is not None else None
        if near is None and self.lines is not None:  # "that line" just after building it, wherever it went
            last = self.lines.latest(me["x"], me["y"], within_m=5000)
            if last and time.time() * 1000 - last["id"] < 30 * 60 * 1000:
                near = last
        if name and not product and not re.fullmatch(r"(?:(?:that|this|the|last|latest|ore|same|whole|line|setup|one|it|base|factory)\s*)+", name, re.I):
            return False  # a part I have no line for: never the nearest one instead
        if not product and near is None:  # Dec 30: "rebuild this line" is the one by the player, built vertical (Steve's rule); it
            # once took "the last line I built" 950 m away and rebuilt that one flat, twice.
            self._assign(Order(bot, "rebuild the ore line by you as a tower (smelters on floor 1, a hallway on each floor)",
                               m["sender"], m["id"],
                               steps=[advisor.Step("take the old line down and build it as a tower by its Miner",
                                                   "tower", {"near": [me["x"], me["y"]]})]))
            return True
        # "that line" is the one built last; "the iron rod line" the last of those. Lines can be far from the
        # player (the best free node may be 1 km out), so anything within 5 km.
        line = near if not product else (self.lines.latest(me["x"], me["y"], product=product, within_m=5000)
                                         if self.lines is not None else None)
        if not line:
            self.say(bot, "I only rebuild lines I built (I keep a list), and none is within 5 km of you. "
                          "Tell me what to build and I'll build it fresh.")
            return True
        standing = still_there(self._call, line)
        if not standing:
            self.lines.remove(line["id"])
            self.say(bot, f"The {line['product']} line I built here isn't standing any more.")
            return True
        # Only take apart a line that is still the way it was built: every machine, belt and box where it was
        # left (Steve's save once came back from an older save and a rebuild took a different line half apart).
        if built_onto(self._call, line):
            self.say(bot, f"You've built onto the {line['product']} line at ({round(line['node']['x'])}, "
                          f"{round(line['node']['y'])}) (its container feeds something), so I won't take it apart. "
                          f"Say \"{bot}, make this line more efficient\" near it and I'll suggest a better one beside it.")
            return True
        solid = lambda ps: {(p["cls"], round(p["x"]), round(p["y"])) for p in ps if "PowerLine" not in p["cls"]}
        gone = solid(own_pieces(line)) - solid(standing)
        if gone:
            self.say(bot, f"The {line['product']} line here doesn't match what I built ({len(gone)} of its pieces "
                          f"aren't where I left them), so I won't take it apart. Say \"{bot}, build a "
                          f"{line['product'].lower()} line\" for a fresh one.")
            return True
        n = line["node"]
        more = int(r.group(2)) if r.group(2) else None
        step = advisor.Step(f"Take down the {line['product']} line at ({round(n['x'])}, {round(n['y'])}) "
                            f"({len(standing)} pieces, the refund goes to you) and build it again"
                            + (f" with {more} machines" if more else " with my current layout"),
                            "rebuild_line", {"line_id": line["id"], "machines": more})
        plan = advisor.Plan(f"the {line['product']} line", steps=[step])
        self.pending[bot] = plan
        self.say(bot, f"1) {step.text}. Say \"{bot}, do it\" or \"{bot}, no\".")
        return True

    def _improve(self, bot: str, text: str) -> bool:
        """'make this line more efficient' about a line the player built: compare it with the best layout the
        unlocks allow and offer to build that (theirs keeps running). Lines Rusty built go through _rebuild."""
        if not advisor.IMPROVE_RE.search(text) or not re.search(r"\b(line|setup|this|it|factory|screws?)\b", text, re.I):
            return False
        plan = advisor.improve_plan(self._call, bot)
        if plan is None:
            return False
        if plan.steps:
            self.pending[bot] = plan
        self.say(bot, plan.message(bot))
        return True

    def _line_job(self, bot: str, wait: Callable[[float], Any], call: Callable[..., dict[str, Any]]):
        def job(args: dict[str, Any]) -> dict[str, Any]:
            r = build_production_line(call, wait, args, bot=bot)
            if "error" in r:
                if r["error"].startswith("blocked"):
                    return {"error": f"I can't build it yet: {needs_short(r.get('needs', {}))} (the parts are on your To Do list)"}
                return {"error": r["error"]}
            if self.lines is not None:
                self.lines.add(r, bot=bot)
            stages = " -> ".join(f"{st['machines']} {st['makes']}" for st in r.get("stages", []))
            extra = f" Problems: {'; '.join(r['problems'][:4])}." if r.get("problems") else ""
            return {"report": f"Built: {stages}, about {r['expectedPerMin']:.0f}/min; {r['machinesProducing']} of "
                              f"{r['machines']} machines working.{extra}"}
        return job

    def _teardown(self, bot: str, text: str, m: dict[str, Any]) -> bool:
        """'tear down this screw line': the nearest line a bot built (within 150 m of the player), as a plan to agree
        to; its pieces and what they hold come back, and the items go into storage (Steve: "tearing down and
        rebuilding factories in the name of efficiency" is part of the game)."""
        if tidy.CLEAN_RE.search(text):  # "clean up any machines that are not essential" (Dec 31)
            found = tidy.idle(self._call)
            if not found:
                self.say(bot, "Every machine and every empty box has a belt on it, so nothing is clearly unused. Name what you want gone.")
                return True
            steps = [advisor.Step(what, "clean_up", {"spots": spots}) for what, spots in tidy.groups(found)]
            self.pending[bot] = advisor.Plan("the cleanup", steps=steps)
            self.say(bot, "No belt touches these, so they do nothing: " + "; ".join(f"{k}) {s.text}" for k, s in enumerate(steps, 1))
                     + ". Which should I take down? The parts go into the containers. Say the numbers, all or none.")
            return True
        cut = assembly.REMOVE_RE.match(text.strip())
        if cut:
            last = assembly.last_cell() if cut.group(1) else None
            lines = self.lines.all() if self.lines else []
            if cut.group(1) and lines and (not last or lines[-1]["id"] / 1000 > last["time"]):
                n = lines[-1]["node"]  # a whole line is newer than any cell
                return self._teardown(bot, f"tear down this line at {n['x']:.0f}, {n['y']:.0f}", m)
            me = last or self._call("get_player_state").get("positionMeters") or {"x": 0, "y": 0, "z": 0}
            said = (cut.group(2) or "").strip()
            product = assembly.product_for(f"build {said}") if said else None
            cell = assembly.cell_at(self._call, me["x"], me["y"], me["z"], 2.0 if last else 150.0, product) if product or not said else None
            if not cell:
                self.say(bot, "I don't see an Assembler with only its own boxes within 150 m of you, so I'm leaving everything standing.")
                return True
            a = cell["assembler"]
            step = advisor.Step(f"Take down the {cell['product']} Assembler at ({a['x']:.0f}, {a['y']:.0f}), its {len(cell['boxes'])} boxes and "
                                f"{len(cell['belts'])} belts, and put it all into the containers", "remove_cell", {"at": [a["x"], a["y"], a["z"]]})
            self.pending[bot] = advisor.Plan(f"the {cell['product']} Assembler", steps=[step])
            self.say(bot, f"1) {step.text}. Say \"{bot}, do it\" or \"{bot}, no\".")
            return True
        spot = re.search(r"\s+at\s*\(?\s*(-?\d+(?:\.\d+)?)\s*[, ]\s*(-?\d+(?:\.\d+)?)\s*\)?\s*$", text.strip())
        r = TEARDOWN_RE.match(text.strip()[:spot.start()] if spot else text.strip())
        if not r or self.lines is None:
            return False
        name = re.sub(r"\s*\b(?:line|setup|factory|last|nearest|old)\b", "", r.group(1) or "", flags=re.I).strip()
        product = line_product(name) if name else None
        if name and not product:  # Dec 31: "the screw line" wasn't understood and the nearest line, plates, was offered
            self.say(bot, f"I have no {name} line on my list of lines I built, so I'm leaving everything standing.")
            return True
        # "... at (-1667, -266)": that line; otherwise the one nearest the player.
        me = ({"x": float(spot.group(1)), "y": float(spot.group(2))} if spot else
              self._call("get_player_state").get("positionMeters", {"x": 0, "y": 0}))
        line = self.lines.nearest(me["x"], me["y"], product=product, within_m=150)
        if not line:
            self.say(bot, f"I only tear down lines I built, and no {product + ' line' if product else 'line of mine'} is within 150 m of you.")
            return True
        standing = still_there(self._call, line)
        if len(standing) < 0.8 * len(line["pieces"]):  # replaced since (a tower on the same node may use its Miner)
            self.say(bot, f"Most of the {line['product']} line I built at ({line['node']['x']:.0f}, {line['node']['y']:.0f}) is already gone, "
                          "so I'm leaving what's there.")
            return True
        if built_onto(self._call, line):
            self.say(bot, f"You've built onto the {line['product']} line here (its container feeds something), so "
                          "I won't take it apart.")
            return True
        n = line["node"]
        step = advisor.Step(f"Take down the {line['product']} line at ({round(n['x'])}, {round(n['y'])}) "
                            f"({len(line['pieces'])} pieces) and put what it holds into storage", "teardown_line",
                            {"line_id": line["id"]})
        self.pending[bot] = advisor.Plan(f"the {line['product']} line", steps=[step])
        self.say(bot, f"1) {step.text}. Say \"{bot}, do it\" or \"{bot}, no\".")
        return True

    def _teardown_job(self, call: Callable[..., dict[str, Any]]):
        def job(args: dict[str, Any]) -> dict[str, Any]:
            line = next((ln for ln in self.lines.all() if ln["id"] == args["line_id"]), None) if self.lines else None
            if not line:
                return {"error": "I lost track of that line"}
            r = take_down(call, own_pieces(line))
            if r.get("error") or r.get("failed"):
                return {"error": f"took down {r.get('tookDown', 0)} pieces, then: {r.get('error') or r.get('failed')}"}
            self.lines.remove(line["id"])
            kept = storage.put_away(call)
            return {"report": f"Took down {r['tookDown']} pieces of the {line['product']} line (refunded "
                              f"{refund_text(r.get('refunded', {}))}). " + kept.get("report", kept.get("error", ""))}
        return job

    def _rebuild_job(self, bot: str, wait: Callable[[float], Any], call: Callable[..., dict[str, Any]]):
        def job(args: dict[str, Any]) -> dict[str, Any]:
            line = next((ln for ln in self.lines.all() if ln["id"] == args["line_id"]), None) if self.lines else None
            if not line:
                return {"error": "I lost track of that line"}
            r = rebuild_line(call, wait, line, bot=bot, machines=args.get("machines"), book=self.lines)
            if "error" in r:
                return {"error": f"{r['error']} (took down {r.get('tookDown', 0)} pieces; refunded {refund_text(r.get('refunded', {}))})"}
            b = r["built"]
            got = f"took down {r['tookDown']} pieces (refunded {refund_text(r['refunded'])})"
            if r.get("contentsLost"):
                got += f"; {r['contentsLost']}"
            if "error" in b:
                return {"error": f"{got}, but building it again failed: {b['error']}"}
            extra = f" Problems: {'; '.join(b['problems'][:4])}." if b.get("problems") else ""
            return {"report": f"Rebuilt: {got}; the new {b['product']} line has {b['machinesProducing']} of "
                              f"{b['machines']} machines producing.{extra}"}
        return job

    def _watch_command(self, bot: str, text: str) -> bool:
        """'watch me' starts recording the player's builds; 'save that as NAME' turns them into a pattern."""
        if self.patterns is None:
            return False
        if WATCH_RE.match(text.strip()):
            if self.recording:
                self.say(bot, "I'm already watching. Say \"save that as <name>\" when you're done.")
                return True
            r = self._call("start_recording", who="player", name="")
            if "error" in r:
                self.say(bot, f"I can't record here: {r['error']}")
                return True
            self.recording = (r["recording"], bot)
            self.say(bot, "Watching. Build it the way you like it, then say \"save that as <name>\".")
            return True
        m = SAVE_RE.match(text.strip())
        if m:
            if not self.recording:
                self.say(bot, "I wasn't watching. Say \"watch me\" first.")
                return True
            rid, _ = self.recording
            self.recording = None
            rec = self._call("stop_recording", recording=rid)
            try:
                pat = pattern_from_recording(rec, m.group(1).strip())
            except ValueError as e:
                self.say(bot, f"Nothing to save: {e}.")
                return True
            self.patterns.save(pat)
            makes = ", ".join(pat["makes"]) or "nothing yet (no recipe set)"
            self.say(bot, f"Saved \"{pat['name']}\": {len(pat['pieces'])} pieces, makes {makes}, "
                          f"on {pat['anchorResource'] or 'any spot'}. Say \"build {pat['name']}\" any time.")
            return True
        return False

    def _advice(self, bot: str, text: str, m: dict[str, Any]) -> bool:
        """Listen, suggest, then help: 'what should I do next?' / 'help me build X' get a plan in chat;
        'do it', 'do 1 and 3' or 'no' answer the plan the bot suggested last."""
        plan = self.pending.get(bot)
        if plan is not None:
            steps = advisor.pick(text, plan)
            if steps is not None:
                del self.pending[bot]
                if not steps:
                    self.say(bot, "OK, I'll leave that to you.")
                else:
                    if spots := [x for s in steps if s.tool == "clean_up" for x in s.args["spots"]]:  # one job, one save
                        steps = [s for s in steps if s.tool != "clean_up"] + [advisor.Step("the cleanup", "clean_up", {"spots": spots})]
                    self._assign(Order(bot, f"the plan for {plan.goal}", m["sender"], m["id"], steps=steps, agreed=True))
                return True
        t = text.strip()
        if plan is None and advisor.pick(t, advisor.Plan("")) is not None:
            # "do it" / "yes" / "no" with nothing suggested: never let the model guess what "it" is.
            self.say(bot, "I don't have a plan waiting (I forget plans when I restart). Ask me "
                          f'"{bot}, what should I do next?" or "{bot}, rebuild that line" first.')
            return True
        load = ask.deliver(self._call, t)
        if load:  # "transfer the automated wiring to the space elevator" (Dec 31)
            if "error" in load:
                self.say(bot, load["error"])
            else:
                self._assign(Order(bot, f"put {load['item'] or 'the parts it needs'} in the Space Elevator", m["sender"], m["id"],
                                   steps=[advisor.Step("the parts into the Space Elevator", "elevator_pay", load)]))
            return True
        give = ask.want(self._call, t)
        if give:  # "give me all that automated wiring", "I need 500 concrete" with 8,000 in the depot (Dec 31)
            (item, n), = give.items()
            self._assign(Order(bot, f"bring you {n} {item} from the containers", m["sender"], m["id"],
                               steps=[advisor.Step(f"{n} {item} into your inventory", "bring_items", {"items": give})]))
            return True
        ms = goals.named(t, self._call)
        if ms is not None:  # "I need all the resources for the current milestone in my inventory" (Dec 31)
            self._assign(Order(bot, f"get the parts for {ms or 'the current milestone'}", m["sender"], m["id"],
                               steps=[advisor.Step("the milestone's parts into your inventory", "milestone_parts", {"name": ms})]))
            return True
        up = upgrade.parse(t)
        if up:  # "start upgrading belts to meet higher production demand" (Dec 31)
            where_ = "everywhere" if up["all"] else f"within {upgrade.NEAR_M:.0f} m of you" if not up["at"] else "there"
            self._assign(Order(bot, f"upgrade the {up['what']} {where_}", m["sender"], m["id"],
                               steps=[advisor.Step(f"{'faster belts where needed' if up['fit'] else 'better ' + up['what']} {where_}", "upgrade_pieces", up)]))
            return True
        if goals.WIRING_RE.search(t):
            self._assign(Order(bot, "start Automated Wiring in tower 2", m["sender"], m["id"],
                               steps=[advisor.Step("Automated Wiring in tower 2", "start_wiring", {})]))
            return True
        if goals.REVIEW_RE.search(t) and not upgrade.parse(t) and not EFFICIENT_RE.search(t):  # "reconfigure all factories"
            lines, nxt = goals.review(self._call)
            for ln in lines:
                self.say(bot, ln)
            if nxt:
                self.pending[bot] = nxt
                self.say(bot, "What I'd do: " + "; ".join(f"{k}) {s.text}" for k, s in enumerate(nxt.steps, 1)) + ". Say the numbers, all or none.")
            return True
        if goals.PHASE_RE.search(t):  # "help build the next phase of the factories" (Dec 31)
            lines, nxt = goals.phase(self._call)
            for ln in lines:
                self.say(bot, ln)
            if nxt:
                self.pending[bot] = nxt
                self.say(bot, " ".join(f"{k}) {s.text}." for k, s in enumerate(nxt.steps, 1)) + f' Say "{bot}, do it", "{bot}, do 1" or "{bot}, no".')
            return True
        if goals.POWER_RE.search(t):
            self.say(bot, goals.power_text(self._call))
            return True
        if research.STATUS_RE.search(t) and not BUILD_LINE_RE.match(t):  # "how's the milestone going?"
            self.say(bot, research.status_text(self._call))
            return True
        if re.search(r"\b(?:add|build|put up|make)\b.*\bwalls?\b", t, re.I):  # "add walls around this floor"
            at = re.search(r"at\s*\(?\s*(-?\d+(?:\.\d+)?)\s*[, ]\s*(-?\d+(?:\.\d+)?)", t)
            self._assign(Order(bot, "walls along the floor by you", m["sender"], m["id"],
                               steps=[advisor.Step("walls along the long sides of the floor", "walls",
                                                   {"x": float(at.group(1)), "y": float(at.group(2))} if at else {})]))
            return True
        at = re.search(r"\s+at\s*\(?\s*(-?\d+(?:\.\d+)?)\s*[, ]\s*(-?\d+(?:\.\d+)?)\s*\)?\s*$", t)
        ex = extend.EXPAND_RE.search(t[:at.start()] if at else t)
        target = (line_product(ex.group(1)) or assembly.product_for("build " + ex.group(1))) if ex else None
        if target:  # "expand this wire line into a cable line": a machine after the line's box, no model
            self._assign(Order(bot, f"add {target} after the line by you", m["sender"], m["id"],
                               steps=[advisor.Step(f"add a machine making {target} after the line's box", "extend_line",
                                                   {"product": target, **({"near": [float(at.group(1)), float(at.group(2))]} if at else {})})]))
            return True
        if CLEAR_RE.search(t):  # "dismantle everything": a big step; the plan waits for "do it" (never blind)
            me = self._call("get_player_state").get("positionMeters") or {"x": 0, "y": 0, "z": 0}
            step = advisor.Step("take every building down into storage containers by you (the HUB and Space "
                                "Elevator stay)", "clear_map", {"keep": [], "depot": me})
            self.pending[bot] = advisor.Plan("clearing the map", steps=[step])
            self.say(bot, f"1) {step.text}. I save first. Say \"{bot}, do it\" or \"{bot}, no\".")
            return True
        rf = boxfed.REFILL_RE.search(t)
        if rf:  # "refill the towers with the spare modular frames, keep 900": no model (Dec 31)
            self._assign(Order(bot, "refill the Versatile Framework towers", m["sender"], m["id"],
                               steps=[advisor.Step(f"spare Modular Frames into the towers, {rf.group(1)} kept",
                                                   "refill_towers", {"keep": int(rf.group(1))})]))
            return True
        stored = boxfed.product_of(t)
        if stored:  # "build a modular frame tower from the depot": no ore, no model (Dec 31)
            me = self._call("get_player_state").get("positionMeters") or {"x": 0, "y": 0}
            self._assign(Order(bot, f"build {'an' if stored[0] in 'AEIOU' else 'a'} {stored} tower fed from the storage containers", m["sender"], m["id"],
                               steps=[advisor.Step(f"{'an' if stored[0] in 'AEIOU' else 'a'} {stored} tower by the containers, its boxes filled from them",
                                                   "build_factory", {"product": stored, "from_storage": True,
                                                                     "near_x": me["x"], "near_y": me["y"]})]))
            return True
        f = FACTORY_RE.search(t)
        if f and not quota.parse(t) and not NOT_FACTORY_RE.search(t):  # "supply 1000 versatile framework": no model
            g1 = f.group(1).lower()  # "framwork" (Steve's typo, Dec 30) still means Versatile Framework
            product = ("Versatile Framework + Automated Wiring" if g1.startswith(("versatile", "automated"))
                       else "Reinforced Iron Plate" if g1.startswith(("reinforced", "rip")) else "Steel Beam")
            me = self._call("get_player_state").get("positionMeters") or {"x": 0, "y": 0}
            how = ("iron from the nearest free Pure iron node" if product == "Reinforced Iron Plate"
                   else "steel from a Pure iron node and 2 coal nodes")
            self._assign(Order(bot, f"build a {product} factory ({how})",
                               m["sender"], m["id"],
                               steps=[advisor.Step(f"a {product} tower by the nearest Pure iron node"
                                                   + ("" if product == "Reinforced Iron Plate" else " with coal beside it"),
                                                   "build_factory", {"product": product, "near_x": me["x"], "near_y": me["y"]})]))
            return True
        if EFFICIENT_RE.search(t):  # "rebuild the factories on the pure iron nodes to be more efficient": no model
            steps, skipped = efficient_steps(self._call)
            named = [p for p in factory.EFFICIENT if re.search(rf"\b{p.split()[-1]}s?\b", t, re.I)]
            if named:  # "rebuild the rod line on the pure node ...": only that one
                steps = [s for s in steps if s.args["product"] in named]
            for why in skipped:
                self.say(bot, why)
            if steps:
                self._assign(Order(bot, "rebuild the Pure iron node lines to use the whole node", m["sender"], m["id"],
                                   steps=steps))
            elif not skipped:
                self.say(bot, "I found no lines on Pure iron nodes within 400 m of you.")
            return True
        q = quota.parse(t)
        if q:  # "shut the factories down once 1000 smart plating are in the elevator": a watch, no model
            self.say(bot, quota.start(self._call, *q))
            return True
        r = quota.RESUME_RE.search(t)
        if r and not quota.parse(t):
            item = quota.ITEMS[r.group(1).split()[0].lower()]
            self.say(bot, f"Resumed {quota.pause(self._call, item, paused=False)} machines making {item}.")
            return True
        if assembly.ELEVATOR_RE.search(t):  # "make smart plating for the space elevator": a cell feeding it, no model
            part = "Smart Plating"
            self._assign(Order(bot, f"build an Assembler making {part} beside the Space Elevator", m["sender"], m["id"],
                               steps=[advisor.Step(f"an Assembler making {part}, its output belted into the Space Elevator",
                                                   "elevator_cell", {"product": part})]))
            return True
        if tower.REBUILD_RE.search(t):  # "rebuild this base vertical": the ore line nearest the player, no model
            me = self._call("get_player_state").get("positionMeters", {"x": 0, "y": 0})
            self._assign(Order(bot, "rebuild the ore line by you as a tower (smelters on floor 1, a hallway on each floor)",
                               m["sender"], m["id"],
                               steps=[advisor.Step("take the old line down and build it as a tower by its Miner", "tower",
                                                   {"near": [me["x"], me["y"]]})]))
            return True
        run = belts.parse_order(t)
        if run:  # "belt screws to the reinforced plate assembler": a long belt from the box that has them, no model
            item, product = run
            self._assign(Order(bot, f"belt {item} to the {product} Assembler", m["sender"], m["id"],
                               steps=[advisor.Step(f"run a belt of {item} to the {product} Assembler's box", "belt_item",
                                                   {"item": item, "product": product})]))
            return True
        part = assembly.product_for(t)
        if part:  # "build reinforced plates here": an Assembler cell next to the player, no model
            self._assign(Order(bot, f"build an Assembler for {part} here", m["sender"], m["id"],
                               steps=[advisor.Step(f"build an Assembler making {part}, with input and output boxes",
                                                   "assembler_cell", {"product": part})]))
            return True
        if storage.STASH_RE.search(t):  # "put everything in storage containers": no model, do it now
            self._assign(Order(bot, "build storage containers and put your inventory in them", m["sender"], m["id"],
                               steps=[advisor.Step("put your inventory into storage containers", "put_away", {})]))
            return True
        take = storage.take_want(self._call, t) if storage.TAKE_RE.match(t) else None
        if take:  # "collect wire": it's already made, in a container near the player
            (item, n), = take.items()
            self._assign(Order(bot, f"fetch {n} {item} from your storage", m["sender"], m["id"],
                               steps=[advisor.Step(f"Take {n} {item} from your storage containers", "stash",
                                                   {"take": [{"item": item, "count": n}], "radius_m": advisor.STORE_M})]))
            return True
        if advisor.MINERS_RE.search(t) or advisor.GATHER_RE.match(t):  # a direct order: do it now
            if advisor.MINERS_RE.search(t):
                st = advisor.collect_step(self._call)
                steps = [st] if st else []
            else:
                steps = advisor.gather(self._call).steps
            if not steps:
                self.say(bot, "Nothing to collect: your portable miners are empty and there's no ore node within 300 m of you.")
            else:
                self._assign(Order(bot, " then ".join(s.text for s in steps), m["sender"], m["id"], steps=steps))
            return True
        want = advisor.want_from_text(self._call, t) if not advisor.ADVISE_RE.match(t) else None
        if not advisor.ADVISE_RE.match(t) and want is None:
            return False
        plan = advisor.advise(self._call, *(want or (None, None)))
        if plan.steps:
            self.pending[bot] = plan
        msg = plan.message(bot)
        while msg:  # chat lines are short; split long plans
            cut = msg if len(msg) <= 450 else msg[:msg.rfind(" ", 0, 450)]
            self.say(bot, cut)
            msg = msg[len(cut):].strip()
        return True

    def _pattern_for(self, text: str) -> dict[str, Any] | None:
        """'build iron starter' (exactly a saved name) skips the model entirely: zero tokens."""
        if self.patterns is None:
            return None
        m = BUILD_PATTERN_RE.match(text.strip())
        return self.patterns.get(m.group(1)) if m else None

    def _hold(self, bot: str, order: Order, text: str) -> None:
        self.waiting[bot] = order
        self.say(bot, text)

    def _read_back(self, bot: str, low: str) -> bool:
        """The answer to a job that was read back. Anything but a yes or no drops it and is taken as a new order."""
        order = self.waiting.pop(bot, None)
        if order and low in advisor.YES:
            order.agreed = True
            self._assign(order)
            return True
        if order and low in advisor.NO:
            self.say(bot, "OK, I won't. Tell me in other words what you'd like.")
            return True
        return False

    def _answers(self, m: dict[str, Any]) -> str | None:
        """The bot whose open question a line without a name answers; None: ordinary chat."""
        low = _strip_punct(m["text"].lower())
        for bot, at in sorted(self.open.items(), key=lambda x: -x[1]):
            if time.monotonic() - at > OPEN_S or (self.talking and m["sender"] != self.talking):
                continue
            plan, options = self.pending.get(bot), self.choices.get(bot)
            asks = bot in self.waiting or bot in self.meant or bot in self.asked or bool(options)
            if (asks and low in advisor.YES | advisor.NO or plan and advisor.pick(low, plan) is not None
                    or options and gate.option(low, options) or bot in self.asked and low.isdigit()):
                return bot
        return None

    def _setting(self, bot: str, text: str) -> bool:
        """'stop asking' / 'ask me first'."""
        on = True if gate.ON_RE.match(text.strip()) else False if gate.OFF_RE.match(text.strip()) else None
        if on is None:
            return False
        self.confirm = on
        gate.save(on)
        self.say(bot, "OK, I'll say what I understood and wait for your yes before I build, take down or move anything." if on else
                 f"OK, I'll start jobs right away. I still list what I'd take down first. Say \"{bot}, ask me first\" to change it back.")
        return True

    def _assign(self, order: Order) -> None:
        if order.bot is None:
            free = [w for w in self.workers.values() if w.current is None and w.jobs.empty()]
            w = free[0] if free else min(self.workers.values(), key=lambda w: w.jobs.qsize())
            order.bot = w.name
        w = self.workers[order.bot]
        if not order.agreed and not order.think:
            for words in {self.words.get(w.name, ""), order.words} - {""}:
                if why := gate.mismatch(words, order):
                    self.say(w.name, why)
                    return
            if self.confirm and (gate.needs_yes(order) or not order.steps):  # without steps: a slab, a saved pattern
                text, go = gate.echo(self._call, w.name, order)
                if go:
                    self._hold(w.name, order, text)
                else:
                    self.say(w.name, text)
                return
        if w.current is not None or not w.jobs.empty():
            self.say(w.name, f"Queued after my current job: {order.text}")
        w.jobs.put(order)

    # ----- running jobs -----

    def run_job(self, w: BotWorker, order: Order) -> AgentResult:
        w.current, w.stop = order, threading.Event()
        if order.think:
            result = self._understand(w, order)
            if result is not None:
                w.results.append(result)
                w.current = None
                return result
        self.say(w.name, f"On it: {order.text}")
        self._call("bot_set_task", bot=w.name, task=order.text[:100])
        agent = Agent(self.router, w.model, order.text, bot=w.name, should_stop=w.stop.is_set, patterns=self.patterns, lines=self.lines,
                      on_event=lambda e, n=w.name: self.on_event({**e, "bot": n}), **self.agent_kwargs)
        try:
            pat = self._pattern_for(order.text)
            slab = SLAB_RE.match(order.text.strip())
            if order.steps:  # an agreed advisor plan: no model call, no tokens
                r = advisor.carry_out(agent._game_json, agent._wait, order.steps,
                                      report=lambda t, n=w.name: self.say(n, t), should_stop=w.stop.is_set,
                                      jobs={"rebuild_line": self._rebuild_job(w.name, agent._wait, agent._game_json),
                                            "teardown_line": self._teardown_job(agent._game_json),
                                            "build_line": self._line_job(w.name, agent._wait, agent._game_json),
                                            "put_away": lambda args, c=agent._game_json: storage.put_away(c, args.get("keep")),
                                            "assembler_cell": lambda args, c=agent._game_json: assembly.remember(assembly.build_cell(c, args["product"])),
                                            "elevator_cell": lambda args, c=agent._game_json: assembly.remember(assembly.elevator_cell(c, args["product"])),
                                            "tower": lambda args, c=agent._game_json: tower.rebuild(c, tuple(args["near"])),
                                            "efficient": lambda args, c=agent._game_json: factory.efficient(c, tuple(args["near"]), args["product"]),
                                            "milestone_parts": lambda args, c=agent._game_json: goals.fetch_parts(c, args["name"]),
                                            "upgrade_pieces": lambda args, c=agent._game_json: upgrade.run(c, args["what"], args["tier"], args["all"], args["at"], fitted=args["fit"]),
                                            "bring_items": lambda args, c=agent._game_json: ask.bring(c, args["items"]),
                                            "elevator_pay": lambda args, c=agent._game_json: ask.pay(c, args["item"], args.get("count")),
                                            "remove_cell": lambda args, c=agent._game_json: assembly.remove_cell(c, *args["at"]),
                                            "clean_up": lambda args, c=agent._game_json: tidy.clean(c, args["spots"]),
                                            "start_wiring": lambda args, c=agent._game_json: goals.wiring(c),
                                            "refill_towers": lambda args, c=agent._game_json: boxfed.refill(c, int(args["keep"])),
                                            "build_factory": lambda args, c=agent._game_json: tools_mod.build_factory(c, args),
                                            "clear_map": lambda args, c=agent._game_json: clear.clear_map(c, [tuple(b) for b in args.get("keep", [])], args["depot"]),
                                            "belt_item": lambda args, c=agent._game_json: belts.belt_item(c, args["item"], args["product"]),
                                            "extend_line": lambda args, c=agent._game_json: extend.extend(c, args["product"], tuple(args["near"]) if args.get("near") else None),
                                            "walls": lambda args, c=agent._game_json: extend.walls(
                                                c, *((args["x"], args["y"]) if "x" in args else (lambda p: (p["x"], p["y"]))(
                                                    c("get_player_state").get("positionMeters") or {"x": 0, "y": 0})))})
                ok = len(r["done"]) == len(order.steps)
                summary = "All done." if ok else f"Did {len(r['done'])} of {len(order.steps)} steps."
                result = AgentResult(True, ok, summary, 0, 0, {"advisor": 1})
            elif order.line:  # "build an iron ingot line": the whole-line macro, no model call
                r = build_production_line(agent._game_json, agent._wait, order.line, bot=w.name)
                if "error" in r:
                    if r["error"].startswith("blocked"):
                        summary = (f"I can't build it yet: {needs_short(r.get('needs', {}))}."
                                   + (" The parts are on your To Do list." if r.get("needs", {}).get("missing") else ""))
                    else:
                        why = "; ".join(r.get("reasons", [])[:2])
                        summary = f"I couldn't build it: {r['error']}" + (f" ({why})" if why else "")
                    result = AgentResult(True, False, summary, 0, 0, {"line": 1})
                else:
                    if self.lines is not None:
                        self.lines.add(r, bot=w.name)
                    extra = f" Problems: {'; '.join(r['problems'][:4])}." if r.get("problems") else ""
                    a = "an" if r["product"][0] in "AEIOU" else "a"
                    stages = " -> ".join(f"{st['machines']} {st['makes']}" for st in r.get("stages", []))
                    working = f"{r['machinesProducing']} of {r['machines']} machines working"
                    if r["machinesProducing"] < r["machines"] and not any("belt" in p or "power" in p or "recipe" in p
                                                                          for p in r.get("problems", [])):
                        working += " so far (the rest start as items reach them)"
                    summary = (f"Built {a} {r['product']} line on the {r['node'].get('purity') or ''} {r['node']['resource']} node "
                               f"({stages}, about {r['expectedPerMin']:.0f}/min): {working}.{extra} "
                               f"Say \"{w.name}, rebuild that line\" any time.")
                    # "here" can't always be here: say so when the nearest free node is a walk away (Steve asked for
                    # a wire line "here" and got one 1 km off with no word why).
                    me = self._call("get_player_state").get("positionMeters")
                    if me and r["node"].get("x") is not None:
                        d = math.dist((me["x"], me["y"]), (r["node"]["x"], r["node"]["y"]))
                        if d > 150:
                            summary += (f" It's {d:.0f} m from you at ({round(r['node']['x'])}, {round(r['node']['y'])}): "
                                        f"that was the nearest free {r['node']['resource']} node that takes a miner.")
                    result = AgentResult(True, r["machinesProducing"] == r["machines"], summary, 0, 0, {"line": 1})
            elif slab:  # slab mode: deterministic, no model call
                p = self._call("get_player_state").get("positionMeters", {"x": 0, "y": 0})
                r = slab_mode(agent._game_json, agent._wait, (p["x"], p["y"]), count=int(slab.group(1) or 3),
                              bot=w.name, should_stop=w.stop.is_set, report=lambda t, n=w.name: self.say(n, t))
                summary = (f"Slab mode done: {r['slabs']} slabs, {r['foundations']} foundations, {r['areaM2']} m² of build space."
                           if r["slabs"] else "Slab mode stopped before laying anything.")
                result = AgentResult(True, r["slabs"] > 0, summary, 0, 0, {"slab_mode": 1})
            elif pat:  # a saved pattern by exact name: no model call, no tokens
                r = build_pattern(agent._game_json, agent._wait, pat, {}, bot=w.name)
                ok = bool(r.get("working"))
                summary = (f"Built {pat['name']}, making {', '.join(r.get('making', []))}." if ok else
                           f"Built {pat['name']} but it isn't working yet: {'; '.join(r.get('problems', [])[:3]) or r.get('error', '')}")
                result = AgentResult(True, ok, summary, 0, 0, {"pattern": 1})
            else:
                result = agent.run()
        except Exception as e:  # a model or network failure shouldn't kill the crew
            import traceback
            self.on_event({"event": "status", "text": "job error: " + traceback.format_exc()})
            result = AgentResult(False, False, f"I hit an error: {e}", 0, 0)
        w.results.append(result)
        report = result.summary or ("Done." if result.success else "I couldn't finish that.")
        if not result.finished:
            report = f"I ran out of steps. {report}"
        self.say(w.name, report)
        if (order.steps or order.line) and not result.success and not w.stop.is_set() \
                and not report.startswith("I can't build it yet"):  # that one already says what is needed
            self._second_look(w, order)
        self._call("bot_set_task", bot=w.name, task="idle")
        w.current = None
        return result

    def run_pending(self) -> list[AgentResult]:
        """Run every queued job to completion, one at a time (deterministic; used by tests)."""
        out = []
        for w in self.workers.values():
            while not w.jobs.empty():
                out.append(self.run_job(w, w.jobs.get()))
        return out

    def check_progress(self) -> None:
        """Milestones and research: say what changed, and offer lines for the next milestone (waits for a yes)."""
        if not self.workers:
            return
        bot = next(iter(self.workers))
        busy = self.open.get(bot, -OPEN_S) > time.monotonic() - OPEN_S
        msgs, plan = self.progress.check(self._call, bot, self.lines.all() if self.lines is not None else None)
        if any("Unlocked:" in x and goals.WIRING in x for x in msgs):  # the tower for it has been waiting (Dec 31)
            r = goals.wiring(self._call)
            msgs = [*msgs, r.get("report") or r["error"]]
        q = quota.check(self._call)
        if q:
            msgs = [*msgs, q]
        for m in msgs:
            self.say(bot, m)
        if plan and not busy and not any(bot in x for x in (self.pending, self.meant, self.waiting, self.choices)):
            self.talking = ""
            self.pending[bot] = plan
            msg = plan.message(bot)
            while msg:
                cut = msg if len(msg) <= 450 else msg[:msg.rfind(" ", 0, 450)]
                self.say(bot, cut)
                msg = msg[len(cut):].strip()

    def start(self, poll_seconds: float = 2.0, progress_seconds: float = 30.0) -> None:
        """Run forever: one thread per bot working its queue, plus this thread polling chat."""
        for w in self.workers.values():
            t = threading.Thread(target=self._worker_loop, args=(w,), daemon=True, name=f"bot-{w.name}")
            t.start()
            self._threads.append(t)
        next_progress = 0.0
        while not self._shutdown.is_set():
            try:
                self.poll()
                if time.monotonic() >= next_progress:
                    next_progress = time.monotonic() + progress_seconds
                    self.check_progress()
            except Exception as e:  # the game closed or is restarting: wait for it instead of dying
                self.on_event({"event": "status", "text": f"lost the game ({type(e).__name__}); waiting for it to come back"})
                self._wait_for_game()
                continue
            self._shutdown.wait(poll_seconds)

    def _wait_for_game(self) -> None:
        while not self._shutdown.is_set():
            self._shutdown.wait(10)
            try:
                if self.reconnect is not None:
                    self.router = self.reconnect()
                self.last_chat_id = self._call("get_chat_messages", since_id=0, limit=1000).get("lastId", 0)
                self.on_event({"event": "status", "text": "the game is back; listening again"})
                return
            except Exception:
                continue

    def _worker_loop(self, w: BotWorker) -> None:
        while not self._shutdown.is_set():
            try:
                order = w.jobs.get(timeout=0.5)
            except queue.Empty:
                continue
            self.run_job(w, order)

    def shutdown(self) -> None:
        self._shutdown.set()
        for w in self.workers.values():
            w.stop.set()
