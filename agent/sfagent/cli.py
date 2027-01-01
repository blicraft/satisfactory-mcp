"""sfagent command line.

  sfagent pretend-game [--port 8898] [--token TOKEN] [--speed 60]
      Run the pretend game on localhost, answering like the mod.

  sfagent run --goal "Build a working iron ingot line" --model anthropic/<model>
              [--server game=http://127.0.0.1:8898/mcp] [--token-file mcp_token.txt]
              [--server modeler=http://127.0.0.1:PORT/mcp] [--survival] [--allow dismantle]
              [--knowledge knowledge.sqlite3] [--max-steps 40] [--log run.jsonl]
      Run the agent against one or more MCP servers. The first --server is the game.
      Tokens: --token NAME=TOKEN or --token-file PATH (applies to the first server).

  sfagent crew --bot Rusty --bot Sparky=ollama/<model> --model anthropic/<model> [server options as for run]
      Spawn bot teammates and let them take orders from in-game chat. A bot can name
      its own model (NAME=MODEL); others use --model.

  sfagent say "Rusty, build an iron ingot line" [--as Steve] [server options]
      Post a chat message (handy with the pretend game, where there's no game window).

  sfagent bench --model ollama/<model> [--model anthropic/<model>] [--toolset simple|full|both] [--repeat 3]
              [--scenario iron_line] [--out bench_results.jsonl]
      Score models on set jobs in the pretend game, with tokens used. No game or server needed.

  sfagent bench-report [--file bench_results.jsonl]
      Compare every model and tool set you've benchmarked.

Add --tools simple to run or crew to give small models the short tool list.
Add --patterns DIR to run or crew to use patterns learned by watching you play
(in game chat: "Rusty, watch me" ... "Rusty, save that as iron starter" ... "Rusty, build iron starter").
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

    world = FakeWorld(speed=args.speed)
    world.fair_play = args.fair_play
    for item in args.lock or []:
        world.locked[item] = "a HUB upgrade (pretend)"
    srv, token = make_server(world, port=args.port, token=args.token)
    print(f"pretend game on http://127.0.0.1:{args.port}/mcp  token: {token}  speed: {args.speed}x"
          f"{'  fair play' if args.fair_play else ''}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


def _servers(args) -> list[McpServer]:
    tokens = dict(t.split("=", 1) for t in args.token)
    servers = []
    for i, spec in enumerate(args.server or ["game=http://127.0.0.1:8898/mcp"]):
        name, url = spec.split("=", 1) if "=" in spec else (f"s{i}", spec)
        token = tokens.get(name)
        if token is None and i == 0 and args.token_file:
            token = Path(args.token_file).read_text(encoding="utf-8").strip()
        servers.append(McpServer(name, HttpTransport(url, token)).connect())
    return servers


def _show(e):
    who = f"{e['bot']} " if e.get("bot") else ""
    if e["event"] == "tool":
        print(f"  {who}[{e['step']}] {e['name']}({json.dumps(e['args'])[:120]}) -> {'ERROR ' if e['error'] else ''}{e['result'][:160]}")
    elif e["event"] == "model" and e.get("content"):
        print(f"{who}[{e['step']}] {e['content'][:300]}")
    elif e["event"] == "chat":
        print(f"<{e['bot']}> {e['text']}")
    elif e["event"] == "status":
        print(f"[crew] {e['text']}")


def _cmd_run(args) -> int:
    from .llm import LiteLLMChat
    from .loop import Agent

    model = args.model or os.environ.get("SFAGENT_MODEL")
    if not model:
        print("set --model or SFAGENT_MODEL (a LiteLLM model string)", file=sys.stderr)
        return 2
    servers = _servers(args)
    knowledge = None
    if args.knowledge:
        from .knowledge import KnowledgeStore

        knowledge = KnowledgeStore(args.knowledge)

    from .patterns import PatternLibrary

    agent = Agent(ToolRouter(servers), LiteLLMChat(model, api_base=args.api_base), args.goal,
                  patterns=PatternLibrary(args.patterns) if args.patterns else None,
                  knowledge=knowledge, creative=not args.survival, allow=set(args.allow), toolset=args.tools,
                  max_steps=args.max_steps, log_path=args.log, on_event=_show)
    result = agent.run()
    print(json.dumps(result.__dict__, indent=2))
    return 0 if result.success else 1


def _cmd_crew(args) -> int:
    from . import gate
    from .crew import Crew
    from .llm import LiteLLMChat

    models = {}
    for spec in args.bot:
        name, _, m = spec.partition("=")
        m = m or args.model or os.environ.get("SFAGENT_MODEL")
        if not m:
            print(f"no model for {name}: use --model or {name}=MODEL", file=sys.stderr)
            return 2
        models[name] = LiteLLMChat(m, api_base=args.api_base)
    from .patterns import PatternLibrary

    crew = Crew(ToolRouter(_servers(args)), models, on_event=_show, patterns=PatternLibrary(args.patterns),
                reconnect=lambda: ToolRouter(_servers(args)),
                agent_kwargs={"creative": not args.survival, "allow": set(args.allow), "max_steps": args.max_steps,
                              "log_path": args.log, "toolset": args.tools})
    crew.confirm = gate.load()
    crew.ensure_bots()
    print(f"crew ready: {', '.join(models)}. Talk to them in game chat, e.g. \"{next(iter(models))}, build an iron ingot line\".")
    try:
        crew.start()
    except KeyboardInterrupt:
        crew.shutdown()
    return 0


def _cmd_say(args) -> int:
    router = ToolRouter(_servers(args))
    r = router.call("send_chat_message", {"sender": args.as_, "text": args.text})
    print(r.text)
    return 1 if r.is_error else 0


def _cmd_bench(args) -> int:
    from .bench import report, run_bench
    from .llm import LiteLLMChat

    toolsets = ["simple", "full"] if args.toolset == "both" else [args.toolset]
    models = {m: (lambda m=m: LiteLLMChat(m, api_base=args.api_base)) for m in args.model}

    def show(r):
        print(f"{r.scenario:12} {r.model[:30]:30} {r.toolset:6} {'PASS' if r.success else 'fail'} score={r.score:.2f} "
              f"rate={r.rate_per_min}/min steps={r.steps} tokens={r.prompt_tokens + r.completion_tokens or r.sent_chars // 4}")

    rows = run_bench(models, toolsets, repeat=args.repeat, only=args.scenario, out=args.out, on_result=show)
    print()
    print(report([r.__dict__ for r in rows]))
    return 0


def _cmd_bench_report(args) -> int:
    from .bench import report

    rows = [json.loads(l) for l in Path(args.file).read_text(encoding="utf-8").splitlines() if l.strip()]
    print(report(rows))
    return 0


def _server_args(r) -> None:
    r.add_argument("--server", action="append", help="NAME=URL, repeatable; first is the game")
    r.add_argument("--token", action="append", default=[], help="NAME=TOKEN")
    r.add_argument("--token-file", default=None)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="sfagent")
    sub = p.add_subparsers(dest="cmd", required=True)

    pg = sub.add_parser("pretend-game")
    pg.add_argument("--port", type=int, default=8898)
    pg.add_argument("--token", default=None)
    pg.add_argument("--speed", type=float, default=60.0, help="game seconds per real second")
    pg.add_argument("--fair-play", action="store_true",
                    help="like the mod's default: tech tree, costs and power apply, no cheat tools")
    pg.add_argument("--lock", action="append", metavar="BUILDING",
                    help="with --fair-play, treat this building as not unlocked yet (repeatable)")

    r = sub.add_parser("run")
    r.add_argument("--goal", required=True)
    r.add_argument("--model", default=None)
    r.add_argument("--api-base", default=None, help="custom OpenAI-compatible endpoint")
    _server_args(r)
    r.add_argument("--survival", action="store_true", help="deny give_item, teleport and similar")
    r.add_argument("--allow", action="append", default=[], help="allow a tool that is denied by default, e.g. dismantle")
    r.add_argument("--knowledge", default=None)
    r.add_argument("--max-steps", type=int, default=40)
    r.add_argument("--log", default=None)
    r.add_argument("--tools", choices=["full", "simple"], default="full")
    r.add_argument("--patterns", default=None, help="folder of saved patterns")

    c = sub.add_parser("crew")
    c.add_argument("--bot", action="append", required=True, help="NAME or NAME=MODEL, repeatable")
    c.add_argument("--model", default=None)
    c.add_argument("--api-base", default=None)
    _server_args(c)
    c.add_argument("--survival", action="store_true")
    c.add_argument("--allow", action="append", default=[])
    c.add_argument("--max-steps", type=int, default=40)
    c.add_argument("--log", default=None)
    c.add_argument("--tools", choices=["full", "simple"], default="full")
    c.add_argument("--patterns", default="patterns", help="folder where watched patterns are saved")

    b = sub.add_parser("bench")
    b.add_argument("--model", action="append", required=True)
    b.add_argument("--api-base", default=None)
    b.add_argument("--toolset", choices=["simple", "full", "both"], default="both")
    b.add_argument("--repeat", type=int, default=1)
    b.add_argument("--scenario", action="append", default=None)
    b.add_argument("--out", default="bench_results.jsonl")

    br = sub.add_parser("bench-report")
    br.add_argument("--file", default="bench_results.jsonl")

    sy = sub.add_parser("say")
    sy.add_argument("text")
    sy.add_argument("--as", dest="as_", default="Player")
    _server_args(sy)

    args = p.parse_args(argv)
    return {"pretend-game": _cmd_pretend, "run": _cmd_run, "crew": _cmd_crew, "say": _cmd_say,
            "bench": _cmd_bench, "bench-report": _cmd_bench_report}[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
