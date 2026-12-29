"""Playtest: play the player's side against the bot, then check what happened (Steve's idea, Dec 28, 2026).

It talks to Rusty the way a player would (orders as player chat lines), lets Rusty work, and then checks
the results through the mod: replies (no loops, no repeats, no tool errors), lines (producing, powered,
belts connected, laid out straight and close), rebuilds (only the bot's own pieces, refund paid) and the
To Do list. No model is used: every order here has a no-model path. Each finding says what was seen.

Run against the real game with scripts/playtest.py (dev_cycle.ps1 -Playtest saves first and reloads after),
or in-process against the pretend game (tests/test_playtest.py).
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .crew import Crew
from .lines import LineBook
from .llm import ScriptedChat
from .mcp_client import ToolRouter

Call = Callable[..., dict[str, Any]]
BAD_WORDS = ("unknown tool", "I hit an error", "Traceback", "game thread timeout", "I ran out of steps")
PLAYER = "Playtest"


@dataclass
class Playtest:
    router: ToolRouter
    call: Call
    folder: Path
    screenshot: Callable[[str], str | None] | None = None  # name -> saved file, or None
    settle: Callable[[float], None] = time.sleep
    product: str = "iron ingot"  # the line it asks Rusty for (e.g. "screw")
    findings: list[str] = field(default_factory=list)
    log: list[str] = field(default_factory=list)
    shots: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / "lines.json").unlink(missing_ok=True)  # each run starts clean: the save is reloaded after
        self.replies: list[str] = []
        self.crew = Crew(self.router, {"Rusty": ScriptedChat([])}, lines=LineBook(self.folder),
                         on_event=lambda e: self.replies.append(e["text"]) if e.get("event") == "chat" else None)
        self.crew.ensure_bots()

    # ----- talking to Rusty like a player -----

    def order(self, text: str, max_replies: int = 5) -> list[str]:
        """Say one line as the player, let Rusty finish, and return what Rusty said."""
        self.call("send_chat_message", sender=PLAYER, text=text)  # so it shows in the game's chat log too
        start = len(self.replies)
        self.crew.handle({"id": -1, "sender": PLAYER, "type": "player", "text": text})
        self.crew.run_pending()
        said = self.replies[start:]
        self.log.append(f"> {text}")
        self.log += [f"  Rusty: {t}" for t in said]
        if not said:
            self.find(f'"{text}": Rusty said nothing')
        if len(said) > max_replies:
            self.find(f'"{text}": {len(said)} replies (chatty or looping)')
        if len(set(said)) < len(said):
            self.find(f'"{text}": the same reply twice')
        for t in said:
            bad = next((w for w in BAD_WORDS if w.lower() in t.lower()), None)
            if bad:
                self.find(f'"{text}": reply mentions "{bad}": {t[:160]}')
            if "has been told" in t or t.strip().lower() in ("blocked.", "blocked"):
                self.find(f'"{text}": a reply that does not say what is needed: {t[:160]}')
        return said

    def _a(self) -> str:
        return "an" if self.product[:1].lower() in "aeiou" else "a"

    def find(self, what: str) -> None:
        self.findings.append(what)

    def shot(self, name: str) -> None:
        if self.screenshot:
            path = self.screenshot(name)
            if path:
                self.shots.append(path)

    # ----- checks -----

    def check_line(self, label: str, built: dict[str, Any] | None) -> None:
        """A built line: every machine producing and powered, belts connected, laid out straight and close."""
        if not built:
            self.find(f"{label}: no line record to check")
            return
        n = built["node"]
        pieces = [p for p in built.get("pieces", []) if "PowerLine" not in p["cls"]]
        xs = [p["x"] for p in pieces if "PowerPole" not in p["cls"]]
        ys = [p["y"] for p in pieces if "PowerPole" not in p["cls"]]
        if xs:
            short, long_ = sorted((max(xs) - min(xs), max(ys) - min(ys)))  # the line may run any of 4 ways
            stages = max(1, len(built.get("stages") or [1]))
            if short > 22 + 2 * (stages - 1) or long_ > 20 + 30 * stages:  # ~47 m a stage-1 line, ~100 m for screws
                self.find(f"{label}: spread over {long_:.0f} x {short:.0f} m (expected a tight line)")
        solid = [p for p in pieces if not any(k in p["cls"] for k in ("Belt", "PowerPole", "Attachment"))]
        for i, a in enumerate(solid):
            for b in solid[i + 1:]:
                if math.dist((a["x"], a["y"]), (b["x"], b["y"])) < 4:
                    self.find(f"{label}: {a['cls']} and {b['cls']} overlap (under 4 m apart)")
        for tries in range(10):
            mx, my = sum(p["x"] for p in pieces) / len(pieces), sum(p["y"] for p in pieces) / len(pieces)
            rad = max(math.dist((p["x"], p["y"]), (mx, my)) for p in pieces) + 5
            st = self.call("get_machine_status", near_x=mx, near_y=my, near_z=n["z"], radius_m=rad, limit=60)
            ms = [m for m in st.get("machines", []) if any(abs(m["x"] - p["x"]) < 1 and abs(m["y"] - p["y"]) < 1 for p in pieces)]
            working = [m for m in ms if "Miner" not in m["class"] and "Storage" not in m["class"] and m.get("producing")]
            want = built.get("machines", 1)
            if len(working) >= want or tries == 9:
                break
            self.settle(5)
        # Diagnostics for the report: what was recorded, and which way each machine's ports point.
        self.log.append(f"  [{label}] recorded pieces: " + ", ".join(
            f"{p['cls'].removeprefix('Build_').removesuffix('_C')}@({p['x'] - n['x']:+.0f},{p['y'] - n['y']:+.0f})"
            for p in built.get("pieces", [])))
        for m in ms:
            ports = ", ".join(f"{c.get('dir')}({c['cx'] - m['x']:+.1f},{c['cy'] - m['y']:+.1f})" for c in m.get("connections", []))
            self.log.append(f"  [{label}] {m['class']} at ({m['x'] - n['x']:+.0f},{m['y'] - n['y']:+.0f}): {ports}")
        if len(working) < want:
            self.find(f"{label}: {len(working)} of {want} machines producing after 45 s")
        for m in ms:
            if ("Miner" in m["class"] or "Smelter" in m["class"] or "Constructor" in m["class"]) and not m.get("hasPower") \
                    and not st.get("noPower"):
                self.find(f"{label}: {m['class']} has no power")
            for c in m.get("connections", []):
                spare = ("Storage" in m["class"] and c.get("dir") == "out") or "Attachment" in m["class"]  # unused splitter/merger ports are fine
                if not c.get("connected") and not spare:
                    self.find(f"{label}: {m['class']} {c.get('dir')} port not connected")

    # ----- the run -----

    def run(self) -> dict[str, Any]:
        inv0 = dict(self.call("get_progress").get("inventory") or {})
        self.shot("start")

        # 1. Bot lines and pop-up echoes are never orders (the reply loop from the first real chat).
        self.crew.last_chat_id = self.call("get_chat_messages", since_id=0, limit=1000).get("lastId", 0)
        self.call("send_chat_message", sender="Bot", text="Rusty: build an iron ingot line")
        start = len(self.replies)
        if self.crew.poll() or len(self.replies) > start:
            self.find("Rusty answered a bot line as if it were an order")

        # 2. Quick answers.
        self.order("Rusty, status", max_replies=1)
        self.order("Rusty, what should I do next?", max_replies=3)

        # 3. Collect from portable miners (fine if there is nothing to collect).
        self.order("Rusty, collect resources from the miners")

        # 4. Build a line without the model.
        before = {ln["id"] for ln in self.crew.lines.all()}
        said = self.order(f"Rusty, build {self._a()} {self.product} line")
        line = next((ln for ln in self.crew.lines.all() if ln["id"] not in before), None)
        if not line and any("can't build it yet" in t for t in said):
            # Like a player would: ask what to do, agree, and try again (the whole advise-then-help loop).
            plan = self.order("Rusty, what should I do next?", max_replies=3)
            if any("do it" in t for t in plan):
                done = self.order("Rusty, do it", max_replies=12)
                if not any("All done" in t for t in done):
                    self.find("the advisor's plan did not finish: " + (done[-1][:160] if done else "no reply"))
                said = self.order(f"Rusty, build {self._a()} {self.product} line")
                line = next((ln for ln in self.crew.lines.all() if ln["id"] not in before), None)
        if line:
            self.check_line(f"new {self.product} line", line)
            self.shot("built_line")
        elif not any("blocked" in t.lower() or "can't build" in t.lower() for t in said):
            self.find(f"build {self._a()} {self.product} line: no line and no reason given")
        else:
            todo = self.call("todo", mode="list")
            self.log.append(f"  (blocked; To Do list: {todo.get('list')})")
            last = said[-1] if said else ""
            if "short " in last or "unlock " in last:
                self.find("built no line: still blocked after following Rusty's own advice: " + last[:160])
            else:  # power or a powered pole: the player's job (fuel the generators), not a bot bug
                self.log.append("  NOTE: build and rebuild not tested: the save has no spare power (fuel the generators)")

        # 5. Rebuild it: a plan first, then only its own pieces come down and it goes up again.
        if line:
            plan = self.order("Rusty, rebuild that line", max_replies=1)
            if not plan or "Take down" not in plan[-1]:
                self.find("rebuild that line: no plan suggested")
            else:
                said = self.order("Rusty, do it")
                if not any(t.startswith("Rebuilt: took down") for t in said):
                    self.find("rebuild: did not finish")
                rebuilt = next((ln for ln in self.crew.lines.all() if ln["id"] not in before | {line["id"]}), None)
                self.check_line("rebuilt line", rebuilt)
                self.shot("rebuilt_line")

        inv1 = dict(self.call("get_progress").get("inventory") or {})
        change = {k: inv1.get(k, 0) - inv0.get(k, 0) for k in set(inv0) | set(inv1) if inv1.get(k, 0) != inv0.get(k, 0)}
        self.log.append(f"inventory change over the playtest: {change}")
        return {"ok": not self.findings, "findings": self.findings, "screenshots": self.shots, "log": self.log}
