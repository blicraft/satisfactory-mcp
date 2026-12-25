# Bot teammates

Goal: bots that play alongside you like other players. You give them jobs in
game chat, each one works in its own part of the map with its own inventory,
and they report back when they're done.

```
you, in game chat:  Rusty, put two smelters on the iron node by the hub
Rusty:              On it: put two smelters on the iron node by the hub
                    (claims the area, walks there, builds, belts, powers, checks)
Rusty:              Iron Ingot line is running.
you:                Team, build a copper ingot line      -> goes to a free bot
you:                Sparky, status   /   Sparky, stop
```

## How it fits together

- **The mod (C++)**, running on the machine that hosts the world (your game, or
  a dedicated server), owns the bots' bodies, inventories and area claims, and
  reads and writes chat. It exposes all of this as MCP tools next to the
  existing build tools.
- **The crew (`agent/sfagent/crew.py`)** watches chat, turns messages addressed
  to a bot into jobs, and runs one agent loop per bot. Each bot can use a
  different model. Bots post "On it" when they start and their summary when
  they finish.
- **The agent loop** runs as a named bot: it fills in the `bot` argument on
  every tool call, so a bot's builds, costs, reach and claims are its own. Bots
  can't teleport the player or spawn more bots, and dismantling stays off
  unless you allow it.

Why bots inside the hosting game rather than a second game client per bot:
one game license, several bots on one server, no second computer running the
game, and no risk under the stores' rules about automated players. The
trade-off is that a bot is a mod-made character, not a real second player
account.

## Companion tools (proposed for the mod)

The pretend game implements these today
(`agent/sfagent/fakegame/companion_tools.json`). The C++ mod does not yet.

| Tool | What it does |
| --- | --- |
| `spawn_bot` | Add a bot with a body and a starter inventory at a point |
| `list_bots`, `bot_state` | Where each bot is, whether it's walking, its task, inventory and claims |
| `bot_move` | Walk a bot to a point; returns distance and estimated seconds |
| `bot_set_task` | Short task line shown in `list_bots` (and later above the bot's head) |
| `claim_area`, `release_area`, `list_claims` | Reserve a circle of the map for a job; overlapping claims are refused |
| `get_chat_messages`, `send_chat_message` | Read chat since an id; post as a bot |

And an optional `bot` argument on `build`, `build_many`, `build_belt`, `wire`,
`wire_chain`, `set_recipe`, `dismantle` and `give_item`. With it, the bot must
stand within 30 m of the spot, pays from its own inventory, and can't build
inside another bot's claim. The human player is never blocked by claims.

## Building it in the C++ mod (next, once the gaming PC is back)

In order, smallest risk first:

1. **Chat.** Read and post through the game's chat manager. The
   FicsitRemoteMonitoring mod already does both (its `getChatMessages` and
   `sendChatMessage` endpoints), so the approach is proven. This alone lets the
   crew take orders in the real game.
2. **Claims.** Plain data kept by the mod (or by the crew, at first). No game
   internals needed.
3. **Bot inventory.** One inventory per bot, held by a bot actor. Change the
   build path so cost comes from the acting bot's inventory instead of the
   player's (today `build` deducts from the player).
4. **A body.** Start with a visible stand-in actor that moves along the ground
   (using the same ground trace as `get_ground_z`), so you can see where each
   bot is working. A full pioneer character with real walking and animation is
   a later step: the unpaid-intern project found that a spawned pioneer without
   a player controller is hard, which is worth reading before trying it.
5. **Multiplayer.** The bot actors must replicate so other players see them.
   Keep the MCP server on localhost of the host, with its token.

To check when starting: which chat functions the current game version exposes,
whether a bot actor can own an inventory component the build gun accepts, and
how bodies show up for clients on a dedicated server.

## Try it now with the pretend game

```bash
cd agent && python -m pip install -e '.[dev]'
sfagent pretend-game --port 8898 --token demo &
export ANTHROPIC_API_KEY=...           # or OPENAI_API_KEY, or a local Ollama model
sfagent crew --bot Rusty --bot Sparky=ollama/<model> --model anthropic/<model> --token game=demo &
sfagent say "Rusty, build an iron ingot line on the normal iron node" --as Steve --token game=demo
sfagent say "Sparky, build a copper ingot line" --as Steve --token game=demo
```

The crew prints each bot's tool calls and chat lines as it works.
