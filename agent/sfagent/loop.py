"""The agent loop: observe, plan, act, check, with any chat model.

Each step the model sees the goal, its notes, and recent tool results, and
answers with tool calls (game tools from the MCP servers plus three local
tools: finish, wait and search_knowledge). The loop runs those calls, feeds
back the results, and stops when the model calls finish or a budget runs out.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import supply, macros, patterns as patterns_mod, slabs, tools as tools_mod
from .llm import ChatModel, Reply, ToolCall
from .mcp_client import ToolResult, ToolRouter

SURVIVAL_DENIED = {
    "teleport_player", "give_item", "set_phase", "spawn_buildable", "move_buildable",
    "lightweight_convert", "lightweight_remove",
}
ALWAYS_ASK = {"dismantle"}
BOT_DENIED = {"teleport_player", "spawn_bot"}  # a bot never moves the human or adds teammates
BOT_ARG_BY_TOOL = {"send_chat_message": "sender"}  # tools that name the actor with another field

BOT_PROMPT = """You are {bot}, a bot teammate working alongside the human player in the same world.
You have your own body and inventory; the game applies your reach, costs and area claims automatically.
- Before building, claim_area around the job site (so other bots stay out), walk there with bot_move,
  and wait for the walk to finish. You can only build within your reach of where you stand.
- Keep your task line short and current with bot_set_task.
- When done, release your claims, then call finish with a one-line report for the player's chat.
- If the order is unclear or impossible, call finish with success=false and say what you need.
"""

# The small tool set for local or cheap models: whole-job actions plus a few looks.
SIMPLE_TOOLS = {"get_player_state", "get_resource_nodes", "bot_state", "list_claims", "send_chat_message",
                "build_production_line", "summarize_area", "finish", "wait", "search_knowledge",
                "list_patterns", "build_pattern", "find_flat_area", "build_foundation_slab",
                "get_progress", "notify_player"} | tools_mod.NAMES | tools_mod.MOD_TOOLS  # Dec 30: Rusty asked for these

# The game's rules hold: tech tree, materials, power. Shared by both prompts.
FAIR_PLAY_RULES = """Play within the game's rules: only build what is unlocked and affordable from the inventory, and only
run machines the power can carry (get_progress shows unlocks, inventory and power). If a result says "blocked",
"locked" or "not enough materials", don't look for a way around it: the player has been told what is needed
(build_production_line sends the in-game notice itself; otherwise use notify_player once), then call finish with
success=false and the list of what is needed.
Every powered building needs a power line to a powered connection with a free slot (a Power Pole Mk.1 takes 4
lines; power_check shows free slots and the longest line allowed, wireMaxM). Put a pole beside new machines and
use wire_chain for runs longer than one line. Poles and Cable cost materials too.
Build up, not out (Steve's rule): put a new line on a floor above or below the existing factory, joined by conveyor
lifts, before spreading sideways. Go long or wide only when it is needed and makes sense (miners on their nodes,
a site too low for another floor, a belt that must reach somewhere far).
Large rebuilds (Steve's rule): dismantle everything first, put what comes back into storage containers (stash), and
build the new factory from those containers.
"""

SIMPLE_PROMPT = """You play Satisfactory through tools. Goal: {goal}
Use build_production_line for whole lines and summarize_area to check. Call finish with a one-line summary when done or stuck.
""" + FAIR_PLAY_RULES + """{mode_rules}{knowledge}"""

SYSTEM_PROMPT = """You are a player bot in the factory game Satisfactory, acting through tools.
Goal: {goal}

How to work:
- Coordinates are meters. Look before you build: player state, resource nodes, machine status.
- Prefer a dry_run build when unsure; the game validates clearance, foundations and cost.
- After placing machines, read get_machine_status for exact connector (cx,cy,cz) and power socket (px,py,pz)
  coordinates, then connect belts output->input and wire sockets to a powered circuit.
- Set recipes on smelters and constructors. Verify with get_machine_status and power_check that items flow
  and machines draw power. Use wait to let production run before checking.
- Keep tool calls purposeful; batch with build_many when placing several machines.
- When the goal is met, or you are stuck, call finish with an honest summary.
""" + FAIR_PLAY_RULES + """{mode_rules}{knowledge}"""

LOCAL_TOOLS = [
    {"name": "finish", "description": "End the run. success=true only if you verified the goal in game state.",
     "inputSchema": {"type": "object", "properties": {"success": {"type": "boolean"}, "summary": {"type": "string"}},
                     "required": ["success", "summary"]}},
    {"name": "wait", "description": "Let game time pass so production can run (seconds, max 120).",
     "inputSchema": {"type": "object", "properties": {"seconds": {"type": "number"}}, "required": ["seconds"]}},
]
KNOWLEDGE_TOOL = {
    "name": "search_knowledge",
    "description": "Search approved build recipes and tips learned from videos and past runs.",
    "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
}


@dataclass
class AgentResult:
    finished: bool
    success: bool
    summary: str
    steps: int
    tool_calls: int
    usage: dict[str, int] = field(default_factory=dict)


class Agent:
    def __init__(
        self,
        router: ToolRouter,
        model: ChatModel,
        goal: str,
        *,
        knowledge=None,
        creative: bool = True,
        allow: set[str] | None = None,
        max_steps: int = 40,
        max_tool_calls: int = 150,
        max_result_chars: int = 4000,
        max_wait_s: float = 120.0,
        log_path: str | Path | None = None,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        bot: str | None = None,
        should_stop: Callable[[], bool] | None = None,
        toolset: str = "full",
        patterns: "patterns_mod.PatternLibrary | None" = None,
        compact: bool = True,
        keep_recent_results: int = 8,
        lines=None,
    ) -> None:
        if toolset not in ("full", "simple"):
            raise ValueError("toolset must be 'full' or 'simple'")
        self.toolset, self.compact, self.keep_recent_results = toolset, compact, keep_recent_results
        self.patterns = patterns
        self.lines = lines  # a LineBook: lines this bot builds are kept, so they can be rebuilt
        self.bot = bot
        self.should_stop = should_stop or (lambda: False)
        self.router, self.model, self.goal = router, model, goal
        self.knowledge, self.creative = knowledge, creative
        self.allow = set(allow or ())
        self.max_steps, self.max_tool_calls = max_steps, max_tool_calls
        self.max_result_chars, self.max_wait_s = max_result_chars, max_wait_s
        self.log_path = Path(log_path) if log_path else None
        self.on_event = on_event
        self.sleep = sleep

    # ----- setup -----

    def denied(self) -> set[str]:
        d = set(ALWAYS_ASK)
        if not self.creative:
            d |= SURVIVAL_DENIED
        if self.bot:
            return (d - self.allow) | BOT_DENIED
        return d - self.allow

    def _bot_field(self, spec: dict[str, Any]) -> str | None:
        """The argument a tool uses to name the acting bot, if any."""
        if not self.bot:
            return None
        props = (spec.get("inputSchema") or {}).get("properties", {})
        name = BOT_ARG_BY_TOOL.get(spec["name"], "bot")
        return name if name in props else None

    def tool_specs(self) -> list[dict[str, Any]]:
        denied = self.denied()
        specs = []
        for t in self.router.specs:
            if t["name"] in denied:
                continue
            field_ = self._bot_field(t)
            if field_:  # the loop fills it in, so the model never has to
                schema = json.loads(json.dumps(t.get("inputSchema") or {}))
                schema.get("properties", {}).pop(field_, None)
                if field_ in schema.get("required", []):
                    schema["required"] = [r for r in schema["required"] if r != field_]
                t = {**t, "inputSchema": schema}
            specs.append(t)
        specs += macros.MACRO_TOOLS + slabs.SLAB_TOOLS + tools_mod.TOOLS + LOCAL_TOOLS
        if self.patterns is not None:
            specs += patterns_mod.PATTERN_TOOLS
        if self.knowledge is not None:
            specs.append(KNOWLEDGE_TOOL)
        if self.toolset == "simple":
            specs = [t for t in specs if t["name"] in SIMPLE_TOOLS]
        return specs

    def system_prompt(self) -> str:
        mode = ("- Creative mode: give_item and teleport_player are allowed.\n" if self.creative else
                "- Survival rules: you cannot spawn items, teleport or skip phases. Build only what inventory pays for.\n")
        kb = ""
        if self.knowledge is not None:
            hits = self.knowledge.search(self.goal, limit=3)
            if hits:
                lines = [json.dumps({k: h[k] for k in h if k not in ("id", "status")})[:800] for h in hits]
                kb = ("\nExamples from experienced players (adapt to the real map; re-check numbers):\n"
                      + "\n".join(f"- {l}" for l in lines) + "\n")
        if self.patterns is not None:
            saved = self.patterns.list()
            if saved:
                kb += ("\nSaved patterns learned from the player (prefer build_pattern when one fits): "
                       + "; ".join(f"{p['name']} (makes {', '.join(p['makes']) or 'nothing set'} on {p['on']})" for p in saved) + "\n")
        template = SIMPLE_PROMPT if self.toolset == "simple" else SYSTEM_PROMPT
        prompt = template.format(goal=self.goal, mode_rules=mode, knowledge=kb)
        return (BOT_PROMPT.format(bot=self.bot) + "\n" + prompt) if self.bot else prompt

    # ----- run -----

    def _log(self, event: dict[str, Any]) -> None:
        event = {"t": round(time.time(), 3), **event}
        if self.on_event:
            self.on_event(event)
        if self.log_path:
            with self.log_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(event) + "\n")

    def _wait(self, seconds: float) -> dict[str, Any]:
        seconds = max(0.0, min(float(seconds), self.max_wait_s))
        pretend = self.router.pretend_server()
        if pretend is not None:
            r = pretend.transport.rpc("pretend/advance", {"seconds": seconds})
            return {"waited_s": seconds, **(r or {})}
        self.sleep(seconds)
        return {"waited_s": seconds}

    def _call_game(self, name: str, args: dict[str, Any]) -> ToolResult:
        args = dict(args)
        spec = next((t for t in self.router.specs if t["name"] == name), None)
        field_ = self._bot_field(spec) if spec else None
        if field_:
            args[field_] = self.bot
        r = self.router.call(name, args)
        if name in supply.TOOLS and ("not enough materials" in r.text or "FGCDUnaffordable" in r.text):
            try:  # Dec 31, real build costs: fetch what's short from the containers and try again
                first = json.loads(r.text)
            except json.JSONDecodeError:
                return r
            again = supply.stocked(self._raw_json, name, args, first)
            return ToolResult(json.dumps(again), "error" in again)
        return r

    def _raw_json(self, _tool: str, **args) -> dict[str, Any]:
        try:
            data = json.loads(self.router.call(_tool, args).text)
        except json.JSONDecodeError as e:
            data = {"error": str(e)}
        return data if isinstance(data, dict) else {"result": data}

    def _game_json(self, _tool: str, **args) -> dict[str, Any]:
        r = self._call_game(_tool, args)
        try:
            data = json.loads(r.text)
        except json.JSONDecodeError:
            data = {"error": r.text}
        return data if isinstance(data, dict) else {"result": data}

    def _local(self, call: ToolCall) -> ToolResult | None:
        if call.name == "wait":
            return ToolResult(json.dumps(self._wait(call.arguments.get("seconds", 0))), False)
        if call.name == "build_production_line":
            r = macros.build_production_line(self._game_json, self._wait, call.arguments, bot=self.bot)
            if self.lines is not None and "error" not in r:
                self.lines.add(r, bot=self.bot)
            return ToolResult(json.dumps(r), "error" in r)
        if call.name == "list_patterns" and self.patterns is not None:
            return ToolResult(json.dumps(self.patterns.list()), False)
        if call.name == "build_pattern" and self.patterns is not None:
            pat = self.patterns.get(str(call.arguments.get("name", "")))
            if not pat:
                return ToolResult(json.dumps({"error": "no such pattern", "saved": [p["name"] for p in self.patterns.list()]}), True)
            r = patterns_mod.build_pattern(self._game_json, self._wait, pat, call.arguments, bot=self.bot)
            return ToolResult(json.dumps(r), "error" in r)
        if call.name == "find_flat_area":
            r = slabs.find_flat_area(self._game_json, call.arguments, bot=self.bot)
            return ToolResult(json.dumps(r), "error" in r)
        if call.name == "build_foundation_slab":
            r = slabs.build_foundation_slab(self._game_json, self._wait, call.arguments, bot=self.bot)
            return ToolResult(json.dumps(r), "error" in r)
        if call.name in tools_mod.NAMES:
            r = tools_mod.run(self._game_json, call.name, call.arguments)
            return ToolResult(json.dumps(r), "error" in r)
        if call.name == "summarize_area":
            return ToolResult(json.dumps(macros.summarize_area(self._game_json, call.arguments)), False)
        if call.name == "search_knowledge" and self.knowledge is not None:
            hits = self.knowledge.search(str(call.arguments.get("query", "")), limit=5)
            return ToolResult(json.dumps(hits)[: self.max_result_chars], False)
        return None

    def _execute(self, call: ToolCall) -> ToolResult:
        if call.name in self.denied():
            return ToolResult(json.dumps({"error": f"{call.name} is not allowed for this run"}), True)
        local = self._local(call)
        if local is not None:
            return local
        return self._call_game(call.name, call.arguments)

    @staticmethod
    def compact_text(text: str) -> str:
        """Re-encode JSON results without spaces and with short numbers, to save tokens."""
        try:
            data = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            return text

        def shrink(v):
            if isinstance(v, float):
                return round(v, 1) if abs(v) >= 1 else round(v, 2)
            if isinstance(v, dict):
                return {k: shrink(x) for k, x in v.items() if x not in (None, [], {}, "")}
            if isinstance(v, list):
                return [shrink(x) for x in v]
            return v

        return json.dumps(shrink(data), separators=(",", ":"), ensure_ascii=False)

    def _trim_history(self, messages: list[dict[str, Any]]) -> None:
        """Shorten old tool results so each turn re-sends less. The newest results stay whole."""
        tool_idx = [i for i, m in enumerate(messages) if m["role"] == "tool"]
        for i in tool_idx[: -self.keep_recent_results] if self.keep_recent_results else tool_idx:
            c = messages[i]["content"]
            if len(c) > 160 and not c.startswith("[older result"):
                messages[i]["content"] = f"[older result, {len(c)} chars, trimmed] " + c[:120]

    def run(self) -> AgentResult:
        specs = self.tool_specs()
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": self.system_prompt()},
            {"role": "user", "content": f"Start. Goal: {self.goal}"},
        ]
        n_calls, nudges = 0, 0
        usage = {"prompt": 0, "completion": 0}
        self._log({"event": "start", "goal": self.goal, "tools": [s["name"] for s in specs]})
        for step in range(1, self.max_steps + 1):
            if self.should_stop():
                self._log({"event": "stopped", "step": step})
                return AgentResult(True, False, "stopped by the player", step, n_calls, usage)
            self._trim_history(messages)
            usage["sent_chars"] = usage.get("sent_chars", 0) + len(json.dumps(messages)) + len(json.dumps(specs))
            reply: Reply = self.model.complete(messages, specs)
            for k, v in reply.usage.items():
                usage[k] = usage.get(k, 0) + v
            assistant: dict[str, Any] = {"role": "assistant", "content": reply.content or None}
            if reply.tool_calls:
                assistant["tool_calls"] = [
                    {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": json.dumps(c.arguments)}}
                    for c in reply.tool_calls
                ]
            messages.append(assistant)
            self._log({"event": "model", "step": step, "content": reply.content, "calls": [c.name for c in reply.tool_calls]})

            if not reply.tool_calls:
                nudges += 1
                if nudges > 2:
                    return AgentResult(False, False, reply.content or "model stopped calling tools", step, n_calls, usage)
                messages.append({"role": "user", "content": "Continue with tool calls, or call finish."})
                continue

            for call in reply.tool_calls:
                if call.name == "finish":
                    ok = bool(call.arguments.get("success"))
                    summary = str(call.arguments.get("summary", ""))
                    self._log({"event": "finish", "success": ok, "summary": summary})
                    return AgentResult(True, ok, summary, step, n_calls, usage)
                n_calls += 1
                if n_calls > self.max_tool_calls:
                    return AgentResult(False, False, "tool call budget used up", step, n_calls, usage)
                res = self._execute(call)
                if self.compact:
                    res = ToolResult(self.compact_text(res.text), res.is_error)
                text = res.text if len(res.text) <= self.max_result_chars else res.text[: self.max_result_chars] + "...(truncated)"
                self._log({"event": "tool", "step": step, "name": call.name, "args": call.arguments,
                           "error": res.is_error, "result": text[:1000]})
                messages.append({"role": "tool", "tool_call_id": call.id, "name": call.name,
                                 "content": ("ERROR " if res.is_error else "") + text})
        return AgentResult(False, False, "step budget used up", self.max_steps, n_calls, usage)
