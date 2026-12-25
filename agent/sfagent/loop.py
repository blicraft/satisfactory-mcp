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

from .llm import ChatModel, Reply, ToolCall
from .mcp_client import ToolResult, ToolRouter

SURVIVAL_DENIED = {
    "teleport_player", "give_item", "set_phase", "spawn_buildable", "move_buildable",
    "lightweight_convert", "lightweight_remove",
}
ALWAYS_ASK = {"dismantle"}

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
{mode_rules}{knowledge}"""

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
    ) -> None:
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
        return d - self.allow

    def tool_specs(self) -> list[dict[str, Any]]:
        denied = self.denied()
        specs = [t for t in self.router.specs if t["name"] not in denied]
        specs += LOCAL_TOOLS
        if self.knowledge is not None:
            specs.append(KNOWLEDGE_TOOL)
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
        return SYSTEM_PROMPT.format(goal=self.goal, mode_rules=mode, knowledge=kb)

    # ----- run -----

    def _log(self, event: dict[str, Any]) -> None:
        event = {"t": round(time.time(), 3), **event}
        if self.on_event:
            self.on_event(event)
        if self.log_path:
            with self.log_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(event) + "\n")

    def _local(self, call: ToolCall) -> ToolResult | None:
        if call.name == "wait":
            seconds = max(0.0, min(float(call.arguments.get("seconds", 0)), self.max_wait_s))
            pretend = self.router.pretend_server()
            if pretend is not None:
                r = pretend.transport.rpc("pretend/advance", {"seconds": seconds})
                return ToolResult(json.dumps({"waited_s": seconds, **(r or {})}), False)
            self.sleep(seconds)
            return ToolResult(json.dumps({"waited_s": seconds}), False)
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
        return self.router.call(call.name, call.arguments)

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
                text = res.text if len(res.text) <= self.max_result_chars else res.text[: self.max_result_chars] + "...(truncated)"
                self._log({"event": "tool", "step": step, "name": call.name, "args": call.arguments,
                           "error": res.is_error, "result": text[:1000]})
                messages.append({"role": "tool", "tool_call_id": call.id, "name": call.name,
                                 "content": ("ERROR " if res.is_error else "") + text})
        return AgentResult(False, False, "step budget used up", self.max_steps, n_calls, usage)
