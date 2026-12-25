"""sfagent command line.

  sfagent pretend-game [--port 8898] [--token TOKEN] [--speed 60]
      Run the pretend game on localhost, answering like the mod.

  sfagent run --goal "Build a working iron ingot line" --model anthropic/<model>
              [--server game=http://127.0.0.1:8898/mcp] [--token-file mcp_token.txt]
              [--server modeler=http://127.0.0.1:PORT/mcp] [--survival] [--allow dismantle]
              [--knowledge knowledge.sqlite3] [--max-steps 40] [--log run.jsonl]
      Run the agent against one or more MCP servers. The first --server is the game.
      Tokens: --token NAME=TOKEN or --token-file PATH (applies to the first server).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .mcp_client import HttpTransport, McpServer, ToolRouter


def _cmd_pretend(args) -> int:
    from .fakegame.server import make_server
    from .fakegame.world import FakeWorld

    srv, token = make_server(FakeWorld(speed=args.speed), port=args.port, token=args.token)
    print(f"pretend game on http://127.0.0.1:{args.port}/mcp  token: {token}  speed: {args.speed}x", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


def _cmd_run(args) -> int:
    from .llm import LiteLLMChat
    from .loop import Agent

    model = args.model or os.environ.get("SFAGENT_MODEL")
    if not model:
        print("set --model or SFAGENT_MODEL (a LiteLLM model string)", file=sys.stderr)
        return 2
    tokens = dict(t.split("=", 1) for t in args.token)
    servers = []
    for i, spec in enumerate(args.server or ["game=http://127.0.0.1:8898/mcp"]):
        name, url = spec.split("=", 1) if "=" in spec else (f"s{i}", spec)
        token = tokens.get(name)
        if token is None and i == 0 and args.token_file:
            token = Path(args.token_file).read_text(encoding="utf-8").strip()
        servers.append(McpServer(name, HttpTransport(url, token)).connect())
    knowledge = None
    if args.knowledge:
        from .knowledge import KnowledgeStore

        knowledge = KnowledgeStore(args.knowledge)

    def show(e):
        if e["event"] == "tool":
            print(f"  [{e['step']}] {e['name']}({json.dumps(e['args'])[:120]}) -> {'ERROR ' if e['error'] else ''}{e['result'][:160]}")
        elif e["event"] == "model" and e.get("content"):
            print(f"[{e['step']}] {e['content'][:300]}")

    agent = Agent(ToolRouter(servers), LiteLLMChat(model, api_base=args.api_base), args.goal,
                  knowledge=knowledge, creative=not args.survival, allow=set(args.allow),
                  max_steps=args.max_steps, log_path=args.log, on_event=show)
    result = agent.run()
    print(json.dumps(result.__dict__, indent=2))
    return 0 if result.success else 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="sfagent")
    sub = p.add_subparsers(dest="cmd", required=True)

    pg = sub.add_parser("pretend-game")
    pg.add_argument("--port", type=int, default=8898)
    pg.add_argument("--token", default=None)
    pg.add_argument("--speed", type=float, default=60.0, help="game seconds per real second")

    r = sub.add_parser("run")
    r.add_argument("--goal", required=True)
    r.add_argument("--model", default=None)
    r.add_argument("--api-base", default=None, help="custom OpenAI-compatible endpoint")
    r.add_argument("--server", action="append", help="NAME=URL, repeatable; first is the game")
    r.add_argument("--token", action="append", default=[], help="NAME=TOKEN")
    r.add_argument("--token-file", default=None)
    r.add_argument("--survival", action="store_true", help="deny give_item, teleport and similar")
    r.add_argument("--allow", action="append", default=[], help="allow a tool that is denied by default, e.g. dismantle")
    r.add_argument("--knowledge", default=None)
    r.add_argument("--max-steps", type=int, default=40)
    r.add_argument("--log", default=None)

    args = p.parse_args(argv)
    return _cmd_pretend(args) if args.cmd == "pretend-game" else _cmd_run(args)


if __name__ == "__main__":
    raise SystemExit(main())
