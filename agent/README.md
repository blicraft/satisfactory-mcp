# sfagent

The outside-the-game half of the bot. The SML mod in this repo runs an MCP
server inside Satisfactory; `sfagent` plans and acts through it with any LLM
(via LiteLLM: Claude, OpenAI, Gemini, OpenRouter, Ollama, LM Studio, vLLM).

## Parts

- `sfagent/loop.py`: the agent loop. Each step the model sees the goal and the
  latest tool results and answers with tool calls; the loop runs them and stops
  when the model calls `finish` or a step or tool-call budget runs out. Local
  tools: `finish`, `wait`, `search_knowledge`. Guardrails: `dismantle` is off
  unless allowed, and `--survival` hides give_item, teleport and similar.
  Every step is logged to a JSONL file if you pass `--log`.
- `sfagent/crew.py`: **bot teammates**. Watches in-game chat, turns messages
  like "Rusty, build an iron ingot line" into jobs, and runs one agent per bot
  (each can use a different model). "Team, ..." goes to a free bot;
  "Rusty, status" and "Rusty, stop" are answered directly. See
  [../docs/COMPANIONS.md](../docs/COMPANIONS.md).
- `sfagent/mcp_client.py`: a small MCP client for the mod's HTTP JSON-RPC
  endpoint, and a router that combines several servers (for example the game
  plus a Satisfactory Modeler bridge; clashing tool names get a prefix).
- `sfagent/llm.py`: model adapters (LiteLLM, and a scripted model for tests).
- `sfagent/fakegame/`: **the pretend game**. It serves the mod's exact tool
  list (`mod_tools.json`, copied from `McpTools.cpp` by
  `scripts/extract_tool_schemas.py`) over the same HTTP endpoint shape, with a
  small simulation: resource nodes, miners, smelters, constructors, storage,
  belts, power lines with a 100 m reach, a fueled coal generator near spawn,
  build costs, clearance checks and dry runs. 20 of the mod's 30 tools work;
  the rest return an error. It also implements the proposed companion tools
  (bots with bodies, inventories, walking, area claims, and chat), which the
  C++ mod doesn't have yet. Rates are the standard early-game ones; build costs
  are approximate. It is a stand-in for testing, not a model of the game.
- `sfagent/knowledge/`: what the bot learns from videos you pick. See
  [../docs/YOUTUBE_LEARNING.md](../docs/YOUTUBE_LEARNING.md).

## Try it without the game

```bash
cd agent
python -m pip install -e '.[dev]'
python -m pytest                         # 32 tests, no game or API key needed

sfagent pretend-game --port 8898 --token demo &
export ANTHROPIC_API_KEY=...             # or OPENAI_API_KEY, or run Ollama locally
sfagent run --model anthropic/<model> --token game=demo \
  --goal "Build a working iron ingot line and confirm ingots reach storage" --log run.jsonl
```

Bot teammates taking chat orders:

```bash
sfagent crew --bot Rusty --bot Sparky --model anthropic/<model> --token game=demo &
sfagent say "Rusty, build an iron ingot line" --as Steve --token game=demo
```

## With the real game (Creative save)

```bash
sfagent run --model ollama/<model> \
  --server game=http://127.0.0.1:8898/mcp \
  --token-file "<game>/FactoryGame/Mods/SatisfactoryMCP/mcp_token.txt" \
  --goal "Build a working iron ingot line"
```

Add `--server modeler=<url>` to give the agent a Satisfactory Modeler bridge
as well. `--knowledge knowledge.sqlite3` adds approved video recipes.

## Knowledge store

```bash
export SFAGENT_MODEL=anthropic/<model>   # or openai/<model>, ollama/<model>, ...
sfagent-kb add https://www.youtube.com/watch?v=<id> --transcript saved.txt --title "Video title"
sfagent-kb list --status unreviewed
sfagent-kb approve 1
sfagent-kb search "iron plate early game"
```

Not tested yet: a run with a real model (no API key was available when this
was written), and anything against the real mod.

