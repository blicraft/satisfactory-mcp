# Satisfactory MCP

> **This is Steve's branch of [ksooad/satisfactory-mcp](https://github.com/ksooad/satisfactory-mcp)** (MIT, original copyright kept in [LICENSE](LICENSE)). On top of the original mod it adds `agent/`, a model-agnostic Python agent (in progress) and a knowledge store the bot learns from, including Satisfactory videos you pick. See [docs/YOUTUBE_LEARNING.md](docs/YOUTUBE_LEARNING.md) and [agent/README.md](agent/README.md).

An in-game MCP server for Satisfactory (SML mod): control building and production from any MCP client (Claude, Hermes, your own script) over HTTP JSON-RPC. All construction goes **through the native hologram pipeline** — the game itself validates placement (clearance, foundations, cost) and builds exactly like a player would.

> Single-player Creative/sandbox only. This is an automation tool, not a multiplayer cheat: the server binds to `127.0.0.1` exclusively.

## Capabilities (29 tools)

| Group | Tools |
|---|---|
| Recon | `get_game_info`, `get_player_state`, `get_buildables_summary`, `find_buildables`, `get_machine_status` (+ connector and power-socket coordinates), `get_ground_z`, `power_check` (+ sockets), `get_resource_nodes`, `resource_node` (inspect / `fix_miner` claim), `list_recipes` |
| Building | `build` (`grid` — world-grid snapping, `flat_z` — level floors, `dry_run` — validate without building), `build_many` (batch in one call), `build_belt` (native `straight`/`curve` build modes, `via` waypoints, `dry_run`), `wire`, `wire_chain` (auto power poles + wires over long spans), `spawn_buildable`, `move_buildable` |
| Lightweight buildables | `lightweight_list`, `lightweight_remove`, `lightweight_convert` — foundations and walls are stored as lightweight instances that plain actor APIs do not see |
| Gameplay | `dismantle`, `set_recipe`, `give_item`, `teleport_player`, `set_phase` |

## Security

- Every `POST /mcp` requires `Authorization: Bearer ***`. The token is read from `Mods/SatisfactoryMCP/mcp.ini` (`token=...`, optional `port=...`) or generated once at first launch into `Mods/SatisfactoryMCP/mcp_token.txt` (stable across restarts).
- Browser drive-by attacks are blocked: no CORS headers at all, foreign `Origin`/`Host` → 403 (DNS-rebinding guard per the MCP spec), non-JSON content type → 415.
- Limits: body ≤ 512 KB, headers ≤ 16 KB, ≤ 8 concurrent connections.
- `/health` stays token-free.

## Client configuration

```json
{
  "mcpServers": {
    "satisfactory": {
      "type": "http",
      "url": "http://127.0.0.1:8898/mcp",
      "headers": { "Authorization": "Bearer <token from mcp_token.txt>" }
    }
  }
}
```

curl:
```bash
curl -s -X POST http://127.0.0.1:8898/mcp \
  -H 'Content-Type: application/json' \
  -H 'Authorization: Bearer ***' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
```

## Building

Requires the [Satisfactory Modding Starter Project](https://docs.ficsit.app/) (v3.12+) and Unreal Engine 5 with the CSS profile.

```bash
# from the StarterProject root
RunUAT.bat -ScriptsForProject=FactoryGame.uproject PackagePlugin \
  -project=FactoryGame.uproject -clientconfig=Shipping -DLCName=SatisfactoryMCP \
  -build -platform=Win64 -nocompileeditor
```

Copy `Mods/SatisfactoryMCP/Binaries/Win64/*.dll` into `<game>/FactoryGame/Mods/SatisfactoryMCP/Binaries/Win64/`.

## Layout

```
Source/SatisfactoryMCP/
  Private/McpHttpServer.cpp   — HTTP server (raw socket, bearer auth, limits)
  Private/McpRpc.cpp          — JSON-RPC 2.0 layer (initialize, tools/list, tools/call)
  Private/McpTools.cpp        — all tools: hologram pipeline, lightweight subsystem, power
  Private/SatisfactoryMCPModule.cpp — starts the server at game startup
```

## Additions in this branch

```
agent/                     — Python side: the sfagent package
  sfagent/loop.py          — agent loop for any LLM (LiteLLM), budgets, guardrails, JSONL log
  sfagent/crew.py          — bot teammates that take orders from in-game chat, one agent per bot
  sfagent/macros.py        — whole-job actions (build a full production line, summarize an area)
  sfagent/bench.py         — benchmark: scores models on set jobs, with tokens used
  sfagent/patterns.py      — watch me play: record your builds, save them as patterns, rebuild anywhere
  sfagent/slabs.py         — foundation slab mode: big slabs that step with the terrain
  sfagent/mcp_client.py    — MCP client and multi-server router
  sfagent/fakegame/        — pretend game that serves this mod's tools for testing without Satisfactory
  sfagent/knowledge/       — schema, SQLite store, YouTube transcript and Gemini ingestion, LLM extraction, CLI
  tests/                   — 53 pytest tests
docs/YOUTUBE_LEARNING.md   — how video learning works and why it is grounding, not training
docs/COMPANIONS.md         — bot teammates: design, proposed companion tools, and the C++ work still to do
docs/WATCH_ME.md           — how the bot learns your building style by watching you play
docs/SLABS.md              — foundation slab mode
```

## License

MIT — see [LICENSE](LICENSE).
