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

import queue
import re
import threading
import json
from dataclasses import dataclass, field
from typing import Any, Callable

from . import advisor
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


@dataclass
class Order:
    bot: str | None  # None = any free bot
    text: str
    sender: str
    message_id: int
    steps: list | None = None  # an agreed advisor plan: carried out without a model


@dataclass
class BotWorker:
    name: str
    model: ChatModel
    jobs: "queue.Queue[Order]" = field(default_factory=queue.Queue)
    current: Order | None = None
    stop: threading.Event = field(default_factory=threading.Event)
    results: list[AgentResult] = field(default_factory=list)


def parse_order(text: str, bot_names: list[str]) -> tuple[str | None, str] | None:
    """Return (bot or None for team, order text), or None if the message isn't for the crew."""
    t = text.strip()
    names = sorted(bot_names, key=len, reverse=True)
    for who in names:  # "Rusty, ...", "@Rusty ...", "rusty: ..."
        m = re.match(rf"^@?{re.escape(who)}\b\s*[,:\-]?\s*(.*)$", t, flags=re.I | re.S)
        if m and m.group(1).strip():
            return who, m.group(1).strip()
    for who in TEAM_WORDS:  # team words need a comma or colon, so "all good" is just chat
        m = re.match(rf"^@?{who}\s*[,:]\s*(.*)$", t, flags=re.I | re.S)
        if m and m.group(1).strip():
            return None, m.group(1).strip()
    return None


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
    ) -> None:
        self.patterns = patterns
        self.recording: tuple[int, str] | None = None  # (recording id, bot who is watching)
        self.router = router
        self.workers = {name: BotWorker(name, m) for name, m in models.items()}
        self.spawn_at = spawn_at
        self.agent_kwargs = agent_kwargs or {}
        self.on_event = on_event or (lambda e: None)
        self.last_chat_id = 0
        self.pending: dict[str, advisor.Plan] = {}  # bot -> the plan it suggested, waiting for a yes
        self._threads: list[threading.Thread] = []
        self._shutdown = threading.Event()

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
        orders = []
        for m in data.get("messages", []):
            self.last_chat_id = max(self.last_chat_id, m["id"])
            if m["sender"] in self.workers or m.get("type", "player") != "player":
                continue  # only players give orders: never bots, pop-up echoes or system lines
            parsed = parse_order(m["text"], list(self.workers))
            if not parsed:
                continue
            bot, text = parsed
            low = text.lower().strip()
            targets = [bot] if bot else list(self.workers)
            if low in STATUS_WORDS:
                for b in targets:
                    w = self.workers[b]
                    self.say(b, f"Working on: {w.current.text}" if w.current else "Free for a job.")
                continue
            if low in STOP_WORDS:
                for b in targets:
                    self.workers[b].stop.set()
                    self.say(b, "Stopping.")
                continue
            if self._watch_command(bot or targets[0], text):
                continue
            if self._advice(bot or targets[0], text, m):
                continue
            order = Order(bot, text, m["sender"], m["id"])
            orders.append(order)
            self._assign(order)
        return orders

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
                    self._assign(Order(bot, f"the plan for {plan.goal}", m["sender"], m["id"], steps=steps))
                return True
        t = text.strip()
        if advisor.MINERS_RE.search(t) or advisor.GATHER_RE.match(t):  # a direct order: do it now
            if advisor.MINERS_RE.search(t):
                st = advisor.collect_step(self._call)
                steps = [st] if st else []
            else:
                steps = advisor.gather(self._call).steps
            if not steps:
                self.say(bot, "Nothing to collect: your portable miners are empty and there's no ore node within 100 m of you.")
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

    def _assign(self, order: Order) -> None:
        if order.bot is None:
            free = [w for w in self.workers.values() if w.current is None and w.jobs.empty()]
            w = free[0] if free else min(self.workers.values(), key=lambda w: w.jobs.qsize())
            order.bot = w.name
        w = self.workers[order.bot]
        if w.current is not None or not w.jobs.empty():
            self.say(w.name, f"Queued after my current job: {order.text}")
        w.jobs.put(order)

    # ----- running jobs -----

    def run_job(self, w: BotWorker, order: Order) -> AgentResult:
        w.current, w.stop = order, threading.Event()
        self.say(w.name, f"On it: {order.text}")
        self._call("bot_set_task", bot=w.name, task=order.text[:100])
        agent = Agent(self.router, w.model, order.text, bot=w.name, should_stop=w.stop.is_set, patterns=self.patterns,
                      on_event=lambda e, n=w.name: self.on_event({**e, "bot": n}), **self.agent_kwargs)
        try:
            pat = self._pattern_for(order.text)
            slab = SLAB_RE.match(order.text.strip())
            if order.steps:  # an agreed advisor plan: no model call, no tokens
                r = advisor.carry_out(agent._game_json, agent._wait, order.steps,
                                      report=lambda t, n=w.name: self.say(n, t), should_stop=w.stop.is_set)
                ok = len(r["done"]) == len(order.steps)
                summary = "All done." if ok else f"Did {len(r['done'])} of {len(order.steps)} steps."
                result = AgentResult(True, ok, summary, 0, 0, {"advisor": 1})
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
            result = AgentResult(False, False, f"I hit an error: {e}", 0, 0)
        w.results.append(result)
        report = result.summary or ("Done." if result.success else "I couldn't finish that.")
        if not result.finished:
            report = f"I ran out of steps. {report}"
        self.say(w.name, report)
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

    def start(self, poll_seconds: float = 2.0) -> None:
        """Run forever: one thread per bot working its queue, plus this thread polling chat."""
        for w in self.workers.values():
            t = threading.Thread(target=self._worker_loop, args=(w,), daemon=True, name=f"bot-{w.name}")
            t.start()
            self._threads.append(t)
        while not self._shutdown.is_set():
            self.poll()
            self._shutdown.wait(poll_seconds)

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
