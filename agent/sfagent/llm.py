"""Chat model adapters. The agent loop only needs `complete(messages, tools)`.

LiteLLMChat covers Claude, OpenAI, Gemini, OpenRouter, Ollama, LM Studio, vLLM
and other OpenAI-compatible endpoints through one model string, for example
"anthropic/<model>", "openai/<model>", "gemini/<model>", "ollama/<model>".
For a custom OpenAI-compatible server, pass api_base (or set OPENAI_API_BASE)
and use "openai/<model>".
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class Reply:
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)


class ChatModel(Protocol):
    def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Reply: ...


def to_openai_tools(specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """MCP tool specs -> OpenAI-style function tools (LiteLLM converts for other providers)."""
    out = []
    for s in specs:
        params = s.get("inputSchema") or {"type": "object", "properties": {}}
        params = {"type": "object", "properties": params.get("properties", {}), **({"required": params["required"]} if params.get("required") else {})}
        out.append({"type": "function", "function": {"name": s["name"], "description": s.get("description", "")[:1024], "parameters": params}})
    return out


class LiteLLMChat:
    def __init__(self, model: str, temperature: float = 0.2, api_base: str | None = None, **extra: Any) -> None:
        self.model, self.temperature, self.api_base, self.extra = model, temperature, api_base, extra

    def complete(self, messages, tools) -> Reply:
        import litellm  # type: ignore

        kwargs = dict(model=self.model, messages=messages, tools=to_openai_tools(tools) if tools else None,
                      temperature=self.temperature, **self.extra)
        # Newer models (e.g. claude-sonnet-5-5) reject a custom temperature; let LiteLLM drop
        # unsupported sampling params instead of failing.
        kwargs.setdefault("drop_params", True)
        if self.api_base:
            kwargs["api_base"] = self.api_base
        resp = litellm.completion(**kwargs)
        msg = resp.choices[0].message
        calls = []
        for tc in getattr(msg, "tool_calls", None) or []:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {"_unparsed": tc.function.arguments}
            calls.append(ToolCall(id=tc.id, name=tc.function.name, arguments=args if isinstance(args, dict) else {}))
        usage = getattr(resp, "usage", None)
        u = {"prompt": getattr(usage, "prompt_tokens", 0) or 0, "completion": getattr(usage, "completion_tokens", 0) or 0} if usage else {}
        return Reply(content=msg.content or "", tool_calls=calls, usage=u)


class ScriptedChat:
    """Test double: a function that sees the conversation and returns the next Reply."""

    def __init__(self, policy: Callable[[list[dict[str, Any]]], Reply]) -> None:
        self.policy = policy
        self.calls = 0

    def complete(self, messages, tools) -> Reply:
        self.calls += 1
        return self.policy(messages)
