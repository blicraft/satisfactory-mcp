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
- `sfagent/macros.py`: **whole-job actions** that run in Python on top of the
  mod's tools, so a model makes one decision instead of fifteen:
  `build_production_line` (miner, splitter, up to 3 machines, merger,
  storage, belts, recipes, power, then a check) and `summarize_area` (counts,
  what's flowing, and a short list of problems).
- `sfagent/patterns.py`: **watch me play**. Turns a recording of your builds
  into a pattern (pieces, belts, power, recipes relative to the node) that a
  bot can rebuild elsewhere in one call. In chat: "Rusty, watch me", "Rusty,
  save that as iron starter", "Rusty, build iron starter" (that last one uses
  no AI model at all). See [../docs/WATCH_ME.md](../docs/WATCH_ME.md).
- `sfagent/slabs.py`: **foundation slab mode**. Finds open, even ground and
  lays large slabs that step with the terrain ("Rusty, slab mode"). No AI
  model needed. See [../docs/SLABS.md](../docs/SLABS.md).
- `sfagent/bench.py`: **benchmark**. Five set jobs in the pretend game, scored
  by what actually reaches storage in a minute (not by what the model claims),
  with steps and tokens recorded for each run.
- `sfagent/mcp_client.py`: a small MCP client for the mod's HTTP JSON-RPC
  endpoint, and a router that combines several servers (for example the game
  plus a Satisfactory Modeler bridge; clashing tool names get a prefix).
- `sfagent/llm.py`: model adapters (LiteLLM, and a scripted model for tests).
- `sfagent/fakegame/`: **the pretend game**. It serves the mod's exact tool
  list (`mod_tools.json`, copied from `McpTools.cpp` by
  `scripts/extract_tool_schemas.py`) over the same HTTP endpoint shape, with a
  small simulation: rolling terrain with a hill and a lake, foundations on an 8 m grid, resource nodes, miners, smelters, constructors, storage,
  belts, power lines with a 100 m reach, a fueled coal generator near spawn,
  build costs, clearance checks and dry runs. 20 of the mod's 30 tools work;
  the rest return an error. It also implements the proposed companion tools
  (bots with bodies, inventories, walking, area claims, chat, and recording what you build), which the
  C++ mod doesn't have yet. Rates are the standard early-game ones; build costs
  are approximate. It is a stand-in for testing, not a model of the game.
- `sfagent/knowledge/`: what the bot learns from videos you pick. See
  [../docs/YOUTUBE_LEARNING.md](../docs/YOUTUBE_LEARNING.md).

## Try it without the game

```bash
cd agent
python -m pip install -e '.[dev]'
python -m pytest                         # 53 tests, no game or API key needed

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

## Fair play (the mod's default)

The bot plays by the game's rules: it builds only what this save has unlocked, pays from your
inventory (wires and power poles too), and runs only what your power can carry. The cheat tools
(`give_item`, `spawn_buildable`, `teleport_player`, `set_phase`, `move_buildable`) are off.

- `get_progress` shows what is unlocked, your inventory, spare power, and whether the save has
  No Build Cost or No Power turned on (those waive the rules for the whole save).
- `build_production_line` and `build_pattern` check the whole job first. If something is
  missing, nothing is placed and you get **one in-game pop-up** (plus a chat line) listing it:
  what to unlock and which milestone unlocks it, how many of which items, how much more power.
- `notify_player` lets any agent show such a pop-up or chat line.
- When materials are short, the job's buildings also go on the game's own **To Do list** (the
  `todo` tool), so the game shows the total materials and what you already have. Asking again
  doesn't pile up entries, and once the bot builds them they come off the list (never below zero;
  the game keeps one entry per building, so it can't tell your entries from the bot's). Locked
  buildings can't go on the list, so the pop-up names what unlocks them.
- If Conveyor Splitter or Merger is still locked, a whole-line job builds the simple line instead
  (miner, one machine, storage) and says so, rather than stopping.
- **A teammate who advises first** (`sfagent/advisor.py`). In chat, "Rusty, what should I do next?" or
  "Rusty, help me build a Miner Mk.1" gets a numbered plan from your save (To Do list, inventory, nodes
  and Portable Miners within 100 m), with what can't be done by hand and why. "Rusty, do it", "do 1 and 3"
  or "no" answers it. Plans and the agreed steps use no model and no tokens. Early-game steps use the
  mod's `hands` (timed hand mining and crafting, one job at a time) and `portable_miner` tools.
- Power follows the game's rules too. Each new line gets its own power pole, wired to the nearest
  powered connection that still has a free slot (a running generator, a working machine or a powered
  pole). A Power Pole Mk.1 takes 4 lines, so 3 machines plus the incoming line; bigger lines get a
  second pole. Runs longer than one power line (`wireMaxM` in `power_check`, read from the game) get
  poles in between. Those poles and the Cable count toward the materials checked up front, nodes
  near power are preferred, and if no powered connection is in reach the pop-up says so. The mod
  refuses over-long lines and lines to a full connector.
- To turn fair play off (for example in a Creative test world), put `fair_play=false` in
  `<game>/FactoryGame/Mods/SatisfactoryMCP/mcp.ini`.
- Try it without the game: `sfagent pretend-game --fair-play --lock "Conveyor Belt Mk.1"`.

## Using as few tokens as possible

Token use is a design rule here. What the loop does about it:

- **Whole-job actions:** `build_production_line` replaces about 15 tool calls.
- **Small tool set:** `--tools simple` shows a model 9 tools instead of about 50,
  with a short system prompt. Good for local models.
- **Compact results:** tool results are re-encoded without spaces, with short
  numbers and empty fields dropped.
- **Trimmed history:** only the newest 8 tool results stay whole; older ones
  shrink to a one-line stub, so long jobs don't re-send everything each turn.
- **Measured:** every run records steps, tool calls and tokens (from the
  provider, or characters sent / 4 when it doesn't report them).

In the pretend game, a scripted step-by-step player built an iron line with 14
tool calls and about 40,000 tokens sent; the whole-line action built a bigger
line (60 ingots/min instead of 30) with 1 call and about 1,700. Those are
scripted players, not real models, so treat them as the ceiling of the saving.

## Benchmark models

```bash
sfagent bench --model ollama/<model> --model anthropic/<model> --toolset both --repeat 3
sfagent bench-report                     # compares every model and tool set run so far
```

Jobs: an iron line, 60 iron ingots/min, concrete, a copper line built by a bot
teammate, and Wire (which needs two steps and the full tool set). Score is
measured output over target; a model that says "done" without building scores 0.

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

