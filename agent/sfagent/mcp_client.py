"""Minimal MCP client for HTTP JSON-RPC servers like the Satisfactory mod.

No dependencies beyond the standard library. Several servers can be combined
with ToolRouter (for example the game plus a Satisfactory Modeler bridge).
"""

from __future__ import annotations

import itertools
import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Protocol


class McpError(RuntimeError):
    pass


class Transport(Protocol):
    def rpc(self, method: str, params: dict[str, Any] | None = None) -> Any: ...


class HttpTransport:
    def __init__(self, url: str, token: str | None = None, timeout: float = 60.0) -> None:
        self.url, self.token, self.timeout = url, token, timeout
        self._ids = itertools.count(1)

    def rpc(self, method: str, params: dict[str, Any] | None = None) -> Any:
        body: dict[str, Any] = {"jsonrpc": "2.0", "id": next(self._ids), "method": method}
        if params is not None:
            body["params"] = params
        req = urllib.request.Request(self.url, data=json.dumps(body).encode(), method="POST")
        req.add_header("Content-Type", "application/json")
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as e:
            raise McpError(f"{self.url}: HTTP {e.code} {e.read()[:200]!r}") from e
        except urllib.error.URLError as e:
            raise McpError(f"{self.url}: {e.reason}") from e
        if not raw:
            return None
        msg = json.loads(raw)
        if "error" in msg:
            raise McpError(f"{method}: {msg['error'].get('message')}")
        return msg.get("result")


class InProcessTransport:
    """Talk to a pretend-game world directly, without HTTP (tests)."""

    def __init__(self, world) -> None:
        import threading

        from .fakegame.server import handle_rpc

        self._world, self._handle, self._lock = world, handle_rpc, threading.Lock()

    def rpc(self, method: str, params: dict[str, Any] | None = None) -> Any:
        resp = self._handle(self._world, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, self._lock)
        if resp is None:
            return None
        if "error" in resp:
            raise McpError(resp["error"]["message"])
        return resp["result"]


@dataclass
class ToolResult:
    text: str
    is_error: bool


class McpServer:
    def __init__(self, name: str, transport: Transport) -> None:
        self.name, self.transport = name, transport
        self.info: dict[str, Any] = {}
        self.tools: list[dict[str, Any]] = []

    def connect(self) -> "McpServer":
        init = self.transport.rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                                 "clientInfo": {"name": "sfagent", "version": "0.1.0"}}) or {}
        self.info = init.get("serverInfo", {})
        try:
            self.transport.rpc("notifications/initialized")
        except McpError:
            pass
        self.tools = (self.transport.rpc("tools/list") or {}).get("tools", [])
        return self

    @property
    def is_pretend(self) -> bool:
        return self.info.get("name") == "satisfactory-mcp-pretend"

    def call(self, tool: str, arguments: dict[str, Any]) -> ToolResult:
        r = self.transport.rpc("tools/call", {"name": tool, "arguments": arguments}) or {}
        text = "\n".join(c.get("text", "") for c in r.get("content", []) if c.get("type") == "text")
        return ToolResult(text=text, is_error=bool(r.get("isError")))


class ToolRouter:
    """Merge tools from several servers. The first server's tool names stay as they are;
    later servers' tools get a "<server>__" prefix only when a name is already taken."""

    def __init__(self, servers: list[McpServer]) -> None:
        self.servers = servers
        self.routes: dict[str, tuple[McpServer, str]] = {}
        self.specs: list[dict[str, Any]] = []
        for s in servers:
            for t in s.tools:
                name = t["name"]
                if name in self.routes:
                    name = f"{s.name}__{t['name']}"
                self.routes[name] = (s, t["name"])
                self.specs.append({**t, "name": name})

    def call(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        if name not in self.routes:
            return ToolResult(json.dumps({"error": f"unknown tool: {name}"}), True)
        server, real = self.routes[name]
        try:
            return server.call(real, arguments)
        except McpError as e:
            return ToolResult(json.dumps({"error": str(e)}), True)

    def pretend_server(self) -> McpServer | None:
        return next((s for s in self.servers if s.is_pretend), None)
