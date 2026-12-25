"""HTTP front end for the pretend game, matching the mod's MCP endpoint.

Same address shape (POST /mcp, GET /health), same bearer-token check, same
JSON-RPC methods and result format as McpRpc.cpp, so the agent cannot tell it
apart from the real mod except by serverInfo.name. One extra method,
"pretend/advance", moves game time forward; the real mod has no such method.
"""

from __future__ import annotations

import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .world import FakeWorld

SERVER_NAME = "satisfactory-mcp-pretend"
MAX_BODY = 512 * 1024


def handle_rpc(world: FakeWorld, req: dict[str, Any], lock: threading.Lock) -> dict[str, Any] | None:
    method = req.get("method")
    rid = req.get("id")

    def result(r: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "result": r, "id": rid}

    def error(code: int, msg: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "error": {"code": code, "message": msg}, "id": rid}

    if method == "initialize":
        return result({"protocolVersion": "2025-03-26", "capabilities": {"tools": {}},
                       "serverInfo": {"name": SERVER_NAME, "version": "0.1.0"}})
    if method in ("notifications/initialized", "initialized"):
        return None
    if method == "ping":
        return result({})
    if method == "tools/list":
        return result({"tools": world.tools_list()})
    if method == "tools/call":
        params = req.get("params")
        if not isinstance(params, dict):
            return error(-32602, "invalid params")
        with lock:
            is_err, text = world.call(str(params.get("name", "")), params.get("arguments") or {})
        return result({"content": [{"type": "text", "text": text}], "isError": is_err})
    if method == "pretend/advance":
        seconds = float((req.get("params") or {}).get("seconds", 0))
        with lock:
            world.advance(max(0.0, min(seconds, 3600.0)))
        return result({"worldTimeSeconds": round(world.now(), 1)})
    return error(-32601, f"method not found: {method}")


def make_server(world: FakeWorld, host: str = "127.0.0.1", port: int = 8898, token: str | None = None):
    token = token or secrets.token_hex(16)
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # quiet
            pass

        def _send(self, code: int, body: str = "", ctype: str = "application/json") -> None:
            data = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/health":
                self._send(200, json.dumps({"ok": True, "server": SERVER_NAME}))
            else:
                self._send(404, json.dumps({"error": "not found"}))

        def do_POST(self):
            if self.path != "/mcp":
                return self._send(404, json.dumps({"error": "not found"}))
            origin = self.headers.get("Origin")
            if origin and not origin.startswith(("http://127.0.0.1", "http://localhost")):
                return self._send(403, json.dumps({"error": "forbidden origin"}))
            if self.headers.get("Authorization") != f"Bearer {token}":
                return self._send(401, json.dumps({"error": "unauthorized"}))
            if "json" not in (self.headers.get("Content-Type") or ""):
                return self._send(415, json.dumps({"error": "content type must be JSON"}))
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                return self._send(413, json.dumps({"error": "body too large"}))
            try:
                req = json.loads(self.rfile.read(n) or b"{}")
            except json.JSONDecodeError:
                return self._send(200, json.dumps({"jsonrpc": "2.0", "error": {"code": -32700, "message": "parse error"}, "id": None}))
            resp = handle_rpc(world, req, lock)
            self._send(200, json.dumps(resp) if resp is not None else "")

    srv = ThreadingHTTPServer((host, port), Handler)
    return srv, token
