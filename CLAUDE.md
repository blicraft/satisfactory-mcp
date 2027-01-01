# Notes for Claude Code on Steve's PC

Read this first. It is the hand-off from the Claude that designed this branch
with Steve. Steve runs this on his Windows gaming PC
(repo at `C:\Users\steve\satisfactory-mcp`, branch
`steve/agent-and-video-knowledge` of `blicraft/satisfactory-mcp`, a fork of
`ksooad/satisfactory-mcp`).

## What this is

An AI bot for Satisfactory that works with any LLM.

- The C++ SML mod in `Source/` (upstream, unchanged) runs an MCP server inside
  the game at `http://127.0.0.1:8898/mcp` (bearer token from
  `Mods/SatisfactoryMCP/mcp_token.txt`; `/health` needs none). Upstream says
  Creative mode only.
- `agent/` is the Python side, `sfagent`: agent loop (LiteLLM), bot teammates
  driven by in-game chat (`crew`), whole-job macros, watch-me-play patterns,
  foundation slab mode, a benchmark, and a **pretend game** that serves the
  mod's exact tool schemas so everything can be tested without Satisfactory.
- `docs/` has the design notes: COMPANIONS.md (bot teammates and the C++ work
  still to do), WATCH_ME.md, SLABS.md, YOUTUBE_LEARNING.md, ONBOARDING.md (a guided
  first session for a new bot, like ADA; design only).

## Steve's standing wishes for this project

- Use as few tokens as possible. Prefer `--tools simple`, whole-job macros and
  the no-model fast paths (saved patterns, slab mode) over step-by-step play.
- Production math: use the Satisfactory Modeler, not a calculator of our own.
- Bots should act like other players he can coordinate with through chat.
- Build vertically (Dec 29): stack new lines on floors above or below the existing factory, joined by
  conveyor lifts. Go long or wide only when it's needed and makes sense (miners sit on their nodes, a far
  source, no room for another floor). Applies to every builder: assembly lines, extend, slabs, long belts.
  Rusty: "rebuild this base vertical" -> `sfagent/tower.py` (Dec 29): survey the ore line by the player (kept in
  ~/.sfagent/tower_survey.json), take it down (Miner stays; full boxes stay), then a tower by the Miner: floor 1 on
  the ground = smelters, one floor per constructor stage 12 m apart, 8 m hallway on one edge, lifts outside the
  edge with top_turn=180, power pole per floor. take_down() removes the last tower by its recorded pieces.
  Lessons: build at_z (aims from 3 m above z, past machines) or the aim hits the floor above / a tree; never aim
  at a tile seam (falls through); a removed foundation keeps collision and shows until a reload; pick the side
  with no rock poking up (a rock spire once ran through two floors). Pilot: copper line at (-1480, -312), works.
  The survey follows belts (connection peers, mod) and refuses a line whose box feeds anything outside it; the
  site is checked before teardown (nothing in the way; an old ground pad becomes floor 1).
- Large rebuilds (Steve, Dec 30): "when I ask for large rebuilds like this I expect rusty to dismantle everything,
  put it in containers and rebuild from those resources". tower.teardown wraps dismantles in `Salvage`: on "no room
  for the refund" the inventory goes into storage containers by the old line (storage.put_away at=) and the dismantle
  is retried; `salvage_take` takes it back before building when building costs. Never force-dismantle to drop refunds.
- Rusty first (Dec 29): anything Steve asks for goes through Rusty in game chat. When it fails, Claude Code
  reads the chat, works out why, fixes Rusty or the mod, restarts Rusty (it runs as `sfagent crew --bot
  Rusty=... --tools simple --token-file ...`; restart it after every code change, or it keeps the old code)
  and has Rusty try again, until it works. Repair damage first (a save from just before is cleanest; ask).
- Full authority over the save (Steve, Dec 29 night): everything on the map, his own builds included, may be
  deleted, moved and rebuilt to be as efficient as possible. Still save before each big change. The game has
  No Power and No Build Cost on (Steve turned them on Dec 29 night).
- Goal (Dec 29 night): taller, more efficient lines, ending in a Smart Plating line feeding the Space Elevator
  (Space Elevator at (-1785, -457); its belt inputs at y -437 and -477, x -1773..-1767).
- Smart Plating tower (Dec 29 night, `sfagent/factory.py`, spec SMART_PLATING): at (-1860..-1820, -328..-280),
  floors z -4.5 / 7.5 / 19.5 / 31.5 / 43.5: 2 smelters; 2 rod (ingots pass on); 2 screw (separate outputs) + plate
  (rods pass on); RIP + Rotor assemblers; Smart Plating. Ore: splitter on the Pure Miner (-1704, -283) belt at
  (-1705, -264) -> landing merger (-1847, -323) on floor 1. Out: 56 m lift at (-1822, -330.5) -> Space Elevator
  south input (-1773, -477). Temporary Smart Plating cell by the north input (-1758, -413) on a small pad.
  Lessons: a ground probe hits instance-drawn mergers/splitters (lift foot landed at 35 m; probe off to the side);
  a 1-4 m shore step needs a short lift (LIFT_MIN_M now 2); Mk.1 lift went 56 m fine; wire a splitter row even
  before its input exists.
- Dec 30: Rusty must be started with the key loaded from the user env (`$env:ANTHROPIC_API_KEY =
  [Environment]::GetEnvironmentVariable('ANTHROPIC_API_KEY','User')` before Start-Process); Claude Code's shell lacks
  it. Kill every `*sfagent.exe*crew*` process before starting one (a failed kill once left 7 Rustys). "Shut down once
  N smart plating" -> `sfagent/quota.py` (count across elevator phases, then pause the makers and everything upstream
  via mod `set_paused`; "resume smart plating"). get_machine_status returns at most 100 machines per call.
  Space Elevator Phase 2 had 1000/1000 Smart Plating on Dec 30; the 20 Smart Plating machines are paused.
- Dec 30 rebuilds: "rebuild this/that line" with no product = the line by the player, as a tower (unless Rusty built
  a line within 100 m or in the last 30 min); it once rebuilt Rusty's last line 950 m away, flat, twice. A tower
  keeps an end box that feeds things outside (the HUB rod box feeds Rotor + Modular Frame) and belts back into it.
  Teardown forces dismantles when No Build Cost is on (a full inventory blocked them and the old line kept the ore).
  Rows on a tile seam fall through (Smelter rows were 10 m apart): plan_floors nudges them. Built: rod tower at
  (-1689..-1665, -310..-286) on the old walled pad (walls removed; reload needed), iron ingot deck at (-2571, -261).
- Full-node towers (Dec 30, Steve: "rebuild the factories with the pure iron nodes to be more efficient"; he chose
  rods + plates, Smart Plating tower left as is): `factory.efficient` / Rusty step "efficient". A Pure Mk.1 Miner =
  120 ore/min = 4 Smelters, Mk.2 belts/lifts (`belts.set_tier(2)`). Rod tower (-1908..-1868, -292..-236): 4 smelters,
  4+4 rod constructors (floor 2 passes spare ingots up), ore by a 12-belt Mk.2 run with a lift bridge over the HUB
  ore belt at (-1702, -252), rods down a lift at (-1890, -294.5) and 19 belts to a landing merger at the rod box.
  Plate tower at (-1444, -428): 4 smelters, 4 plate constructors, ore from the old line's first splitter (-1525, -476).
  Lessons: NEVER force-dismantle a Miner (the node then refuses any Miner; reload fixed it); a full inventory
  refuses refund dismantles, so belts.Run undo now forces (half-runs were left standing and blocked later runs);
  a belt's loose end always stands on a ground pole (no raised hops), cross a belt with merger + lift; 4 machines
  need a merger row (a merger has 3 inputs); keep a kept box's out belt; removed tiles still collide until reload.
- Rusty's tools (Dec 30, Steve: "let's build rusty the tools its asking for"): `sfagent/tools.py` place_machine,
  connect, build_factory (+ mod set_recipe, stash, hands in --tools simple). Versatile Framework tower (factory.steel,
  Rusty: "supply 1000 versatile framework") at (-1092..-1052, -1292..-1252) on Pure iron (-1106, -1352) + coal
  (-1101, -1292), (-1077, -1306): 3 Foundries (one a floor), 2 Steel Beam, 1 VF Assembler; 500 Modular Frames in its
  top-floor box (-1086, -1268, 33.5); VF to a ground box (-1072, -1240). Verified producing. Lessons: lift top_turn
  90 faces the deck (180 faced along the hallway into the next lift); a 2 m belt between splitters is "too steep";
  site checks must cover ground rows too; place a box only after its floor exists. The game crashed once (GPU
  driver, not the mod) and lost 8 minutes (Steve's save-and-close never wrote).
- Map cleared (Dec 30, Steve: "everything means everything"; kept HUB, Space Elevator, VF tower): `sfagent/clear.py`
  clear_map took 786 pieces + 1218 tiles into 43 containers at (-1125, -1250) by the VF tower (52k screws, 30k wire,
  27k concrete, 22k plates, 20k rods, 1256 Modular Frames...). Save "MCP cleared" (reloaded, no phantom floors).
  CRASH lesson: list_buildables shows hidden lightweight templates at (0, 0, -1000); the mod's dismantle on one hit an
  assertion in AFGBuildable::Dismantle and crashed the game. The mod now refuses lightweight-managed buildables; skip
  hidden items; walls/foundations go by lightweight_remove only. Builds 3 km from the player fail ("surface too
  uneven" on every node): the terrain isn't loaded there; the second steel tower (VF + Automated Wiring, spec
  factory.VF_AW) waits for Steve to be near the Pure iron (1162, -156) + Pure coal (1227, -270).
- Tower 2 (Dec 30, Steve picked "feed ore from the depot"): VF + Automated Wiring at (-1116, -500) on the 163 m plateau
  by Pure coal (-1136, -504). The iron belt from Pure iron (-1525, -458) can't climb the 116 m cliff (ledge at 46 m),
  so 2 ore boxes at (-1086/-1074, -507) feed it (~4,300 ore from the depot). Input boxes at (-1110, -476): z223.5 MF
  (150), z235.5 wire (1000), z247.5 cable (2400). Fixed in place: the extra 2-Beam floor (removed), pass U-turns via
  poles, boxes rebuilt with out facing +v. Lessons: Steve's typo "framwork" (FACTORY_RE now "versatile fra\w*");
  a hand-mining rock on a node: mine it with hands; check get_game_info worldTimeSeconds before debugging "nothing
  moves" (the game was paused in a menu).
- Crossed belts (Dec 30, Steve: "rusty is still crossing over lines"): build_production_line picked each merger input
  nearest to one machine at a time; the distances tied within 0.1 m and the east machine got the west input, its belt
  looping over the middle one. macros.side_ports now matches a whole row to ports by side. scripts/fix_crossed.py
  re-belts crossed side belts in the newest 4 lines (fixed 4 mergers: rod, wire, 2 plate). See the game: scripts/
  playtest.py screenshot() captures the game window. devcycle/.tokpath is a /c/... path: turn it into C:/ for Rusty.
- No belt clipping (Dec 30, Steve: "I don't want any clipping with belts"; "feel free to use lifts to adjust for
  height"): pad_cells skipped every cell within 14 m of the node, so a splitter 13 m out stood on the sand and its belts
  cut the pad edge. macros.pad_clear now leaves out only the Miner's footprint and the low stretch of its first belt
  (an S-curve, flat at both openings), and the rows move 4 m at a time until every piece stands on the pad.
  scripts/belt_clips.py checks the newest lines (tile top = tile z + 0.5). Fixed in game: plate splitter moved onto
  the pad at (-1667.3, -282.6). Rod and wire lines checked clean.
- Reinforced Iron Plate tower (Dec 30, Steve: "I asked rusty to make a reinforced iron plate line and I just got a plate
  line"): RIP orders went to the model, which built plate + screw lines and no Assembler. Now FACTORY_RE routes "make a
  reinforced iron plate line" / "I need 100 RIP" to build_factory -> factory.fresh(RIP) (not "...in my inventory" or
  "here"). Spec FRESH[RIP]: 4 smelters; 2 rod (pass ingots); 4 screw (2 streams, ingots carried); 4 plate (2 streams,
  screws carried); 2 RIP Assemblers = 10/min. Built at (-1572, -468) on Pure iron (-1525, -458) (a node with only an
  idle Miner counts as free). Fixed in game: one screw stream lifted floor 3 -> 5 straight; the product lift down stood
  on floor 1's lift (same slot), now it stops at floor 3 into a box at (-1537, -457, 31.5). Tower.floor now skips
  slots within 5 m of an arriving lift and (top floor) slots over a lower floor's merger.
- Bigger rod + plate towers (Dec 30 evening): concrete line at (-1334, -352); "rebuild the rod line on the pure iron node to
  be bigger and more efficient" (naming rod or plate does only that line) -> rod tower (-1884, -308), plate tower
  (-1940, -292), into the old boxes. Fixed: on_pad checks a machine's whole footprint (a Constructor hung over the Miner's
  gap: "too uneven"); find_site counts the climb (it picked a plateau 33 m up); the belt planner samples at 1 m (it planned
  through belts it couldn't see); efficient() gives the kept first belt the new tier (Mk.1 halved the node).
- NO CLIPPING (Steve, Dec 30, standing rule): "a belt should not clip with anything including other belts": not other
  belts, machines, lifts, poles, foundations, walls or the ground. The mod used to build through the game's yellow
  "clipping may occur" warning (soft disqualifier) like the build gun allows; for belts, lifts and conveyor poles it now
  refuses (McpTolerable in McpTools.cpp). Mod tool find_clipping (read-only) lists belts in the world that clip. Route
  around (poles, lifts, mergers) instead; when no route is clean, say so rather than build a clipping belt.
  LESSON (Dec 30): a re-router took 25 clipping belts down and couldn't put them back: the refusal also blocks the
  old route. Recovered by reloading "MCP before unclip". Never remove a belt unless the way back is proven (a
  restore that may clip, e.g. build_belt allow_clip, or a clean dry run); stop at the first failed restore.
  find_clipping noise: NodeMeshActor at a Miner's belt start, and belts on one splitter or merger touching within 2.5 m.
- Coal power (Dec 30 night, Steve: "start building enough coal power capacity so that we can turn off unlimited power"): 8
  Coal-Powered Generators (600 MW) on a deck at (-906, -1436), two rows of 4 facing each other. Each row has its own Normal
  coal node (60/min = 4 x 15) and its own 2 Water Extractors at x -800..-808 (180 of 240 m3/min; a Mk.1 pipe carries 300).
  Full load is about 520 MW, pumps and coal Miners included: add generators before adding much more. Pipes run on a strip 4 m
  above the coal belts. `sfagent/power.py`: wire_area (a pole per two machines, floor by floor), trunk (pole line planned on
  ground heights, reroutes round spots too steep). Every line is now wired; a NEW line needs wire_area + trunk too.
  Mod tools build_pipe (both ends must join, or a loose end on a support) and pipe_check (openings, fuel, water).
  Lessons: never put a piece exactly on a tile seam (falls through); a splitter spur must line up within 0.1 m; aim a pole at the
  ground height with at_z; get_machine_status's radius counts height; the last generators in a row fill last.
- Box-fed towers (Dec 31, Steve: "start using resources we have on hand so that the tower of containers is depleted"):
  "Rusty, build a modular frame tower from the depot" / "build a rotor tower from the depot" -> `sfagent/boxfed.py` (no model).
  Each floor is one straight cell (input boxes -> Assembler -> Assembler -> output box), filled from the containers through the
  player's inventory; as few floors as finish the stock in ~5 h. Built: Modular Frame at (-1016, -1284), 3 floors, 6/min, ~849;
  Rotor at (-996, -1188), 2 floors, 8/min, 960. A failed try leaves the boxes empty; the next order clears it and reuses its floors.
  Lessons: factory CELL is 8 m, not 4; a container's middle must be 5 m from the deck's edge and ~7 m from the next one; place
  every box before the belts. Orders from Claude go through scripts/overnight.py (chat sent by the mod isn't type=player).
- Coal plant (Dec 31): 4 generators burn exactly what a Normal node gives, so a reload with empty generators has them
  flicker. They run at 95% (570 MW) and were filled at 50% clock for 10 game minutes. Save "MCP coal primed" or newer.
- Real costs and power (Dec 31, Steve turned No Build Cost and No Power off): `sfagent/supply.py`. Every build Rusty makes goes
  through Agent._call_game; refused for lack of parts, it fetches them from the containers (never a box that feeds a machine,
  never the 900 Modular Frames in RESERVE, kept for milestones) and retries. build_factory first checks parts and worst-case MW
  (supply.full_load, 499 of 570). Scripts that call the mod directly don't get this: wrap with supply.stocked.
  "Rusty, refill the versatile framework towers with the spare modular frames, keep 900" -> boxfed.refill (saves, restores clocks
  from devcycle/clock_restore.json, shares the spare). Tower 2 had no output box (ground too steep), so it jammed: now at
  (-1088, -447, 163). A container is 10 m long: two tiles.
  Lessons: list_buildables stops at 1000 pieces, power_check at 30 consumers and 20 poles, list_storages at 25 unless limit is given
  (max 200): never call something missing or unwired from those alone. Tile names have a narrow space: use tower.DECK_Q.
- Rusty's orders that failed in chat (Dec 31) -> `sfagent/goals.py`: "get me the parts for <milestone>" (current one by default),
  "automated wiring" (tower 2's top two Assemblers; Stator + Automated Wiring unlock with Advanced Steel Production, and Rusty
  starts them by himself when it's done), "expand the coal plant" (says what it takes; Rusty can't build one yet).
  Copper Sheet tower from the depot at (-1140, -1156), 2 floors, 20/min, ~2036: for Water Extractors and pipes.
  Coal plant plan: Miner Mk.2 (same milestone; 10 Encased Industrial Beam each) doubles both Normal nodes to 120/min = 8 more
  generators; needs Mk.2 belts from the Miners and new Water Extractors + pipes (a Mk.1 pipe is full at 300 m3/min).
- Belt upgrades (Dec 31) -> `sfagent/upgrade.py`, no model. "upgrade all belts to their most efficient speed" (Steve: only the
  belts that are too slow, no faster than needed; nothing is downgraded): mod tool conveyor_network (every belt run with the
  machines at both ends and their rates), `flows` works out what each run carries. "upgrade the belts here / all belts to mk 3",
  "upgrade the miners". Mod tool upgrade builds the better piece over the old one like the build gun.
  Lessons: the old piece's neighbours must be freed and handed to the hologram (mSnappedConnectionComponents) BEFORE Construct,
  or both ends come out loose; a lift hologram keeps both its end components at the foot, so a lift's ends go by slot (0 = foot).
  Try a mod change on spare boxes and belts first, with a belt on top of a lift too. game_check.connect wants the token's text.
- Understanding Steve (Dec 31: "Rusty should be able to read and understand basic commands then call on AI to help when it doesn't
  fully understand") -> `sfagent/understand.py`. Clear orders run by the rules in crew.py, no AI. Anything else (no rule takes it, or
  `unsure`: a question, "don't/but/instead", two orders in one, very long) gets one small AI call (~1,500 tokens) that answers with a
  known order (run by the rules), a question, a remark, or a goal for step-by-step work. A guess that takes things down waits for
  "yes". A ready-made job that fails gets a second AI look that suggests what to do. ADDING AN ORDER: add it to understand.KNOWN too
  (a test checks the rules take every one). Encased Industrial Beam line from the depot: boxfed EIB, built at (-1044, -1316).
  A machine that shows no power right after building: check worldTimeSeconds, the game may be paused.
- Clip checks (Dec 31): `agent/scripts/clip_check.py TOKENFILE` runs every belt's real path (mod tool conveyor_network, shape=true)
  through the Blood checker (tools/belt-clips) and the mod's find_clipping, in seconds. Most buildings are drawn as instances of one
  shared actor: find_clipping called them all "foundation/wall" until it asked the instance manager (ResolveOverlap) whose they are.
- Reinforced Iron Plate tower re-routed (Dec 31), no clips left in it; `agent/scripts/rip_reroute.py` has the pieces to do it (take down,
  build, put back). Steve: make changes while he plays, and go with the recommended option without waiting for him.
  How to lay a floor so nothing crosses: join each row's outputs in mergers right beside the machines, not at the hallway; split off
  what passes a floor BEFORE its splitter row, and lift it straight past floors that don't use it; lift tops face the deck
  (top_turn 90), never the next lift; nest the top floor's inputs (westmost lift to the farthest port). factory.py still builds the old
  way. An old belt goes back exactly with build_belt's DEFAULT mode + allow_clip (curve mode is refused); a lift goes back only once the
  belts around it are off, and there is no allow_clip for lifts. Prove both before a teardown, and stop at the first failed restore.
- Rusty's chat of Dec 31 -> `sfagent/ask.py`, no model: "give me all that automated wiring" / "I need 500 concrete" (from any container on
  the map when that many are there), "how's the X line going?" (and why it stopped), "how many X do we have?". A box that feeds a machine is
  never stock (ask.feeding). goals.wiring fills tower 2's Wire and Cable boxes and says so when it can't.
- Space Elevator hand-over (Dec 31): "transfer the automated wiring to the space elevator" built a Smart Plating cell, because
  assembly.ELEVATOR_RE took any mention of both. Now it needs a build word, and builds nothing the phase doesn't need. Handing parts
  over = ask.deliver/pay -> mod tool elevator_pay (installed Jan 1; tested: 5 Versatile Framework paid from the inventory. It takes
  ALL the player carries of a part, up to what the phase needs). "remove the smart plating assembler" / "remove the last line you built" -> assembly.remove_cell: only an Assembler
  alone with its own boxes; everything goes into the containers. Such cells are not in lines.json. The mod's tool list is split into
  string pieces: a piece over 16 KB doesn't compile (C2026).
- Elevator phase 3 (Dec 31: Versatile Framework 2500, Modular Engine 500, Adaptive Control Unit 100): "help build the next phase" ->
  goals.phase, no model: what it still needs, what's locked, the next towers as a plan. Frames are the bottleneck, not framework
  machines. Built from the depot: Modular Frames out of stored RIP (boxfed MF_RIP, (-1084, -1164), 6/min, ~1500) and Motors (boxfed
  Motor, (-992, -1252), 2.5/min, ~350; its pipes come from tower 2's full, self-refilling pipe box). The RIP tower (-1552, -440) is
  paused for its 83 MW while 5,000+ RIP are in stock. Way on: Oil Processing -> Industrial Manufacturing (Modular Engine, ACU).
- "clean up what is not essential" -> `sfagent/tidy.py`: only machines and empty boxes no belt touches, listed first, each checked again.
  LESSON: compare places from two mod tools with ask._at, never plain round(): z 0.5 vs 0.4999 made a full box look empty.
  After taking something down save again: a restart once loaded the save from before it.
- Asking before acting (Dec 31, Steve: on by default) -> `sfagent/gate.py`, no model. Every job passes Crew._assign: (1) gate.mismatch
  compares the player's own words with the job (another part, or a build for "put X in Y") and refuses; (2) gate.echo says what was
  understood, where and the rough cost, and waits for a yes. Fetching to the inventory and questions aren't asked about. "stop asking" /
  "ask me first" switches it (~/.sfagent/confirm.json). Vague orders ("clean up", "reconfigure all factories", "next phase") look first
  and give a numbered list. "yes" to an A-or-B question asks again. While a question is open (5 min) the same player can answer without
  "Rusty". Crew.confirm is False in scripts and tests; only `sfagent crew` turns it on. ADDING A JOB: if it changes the world, add its
  tool to gate.CHANGES (and gate.BUILDS if it makes a part). Never fall back to "the nearest line" when a named one isn't found.
- YouTube is for grounding only, from transcripts Steve saves himself. No
  downloading or scraping of YouTube.

## Ground rules for you

- Ask Steve before installing anything large, before any download over about
  1 GB, and before changing anything outside this repo folder.
- Never print, log, commit or save an API key. Keys live in Windows user
  environment variables that Steve sets himself.
- Don't create accounts or link accounts for Steve. Linking GitHub to Epic
  Games is his to do; tell him when it's needed.
- Don't push to GitHub unless Steve asks.
- End each stage with a short summary block Steve can paste back to his
  assistant: what ran, the result, and what's needed from him.

## Where things stand (Dec 27, 2026)

Done on this PC: Python 3.12.10, Git 2.55, repo cloned, `agent\.venv` set up,
53 tests pass, pretend game and `sfagent say` work. `.venv/` is now in
`.gitignore` (run `git pull` to get it).

Hardware: RTX 4070 SUPER 12 GB, 31 GB RAM, C: has about 649 GB free (D: is
nearly full, don't use it). Ollama is installed with no models.
Satisfactory is installed at
`C:\Program Files (x86)\Steam\steamapps\common\Satisfactory` (no Mods folder yet).

Missing for the real mod: Visual Studio 2022 with "Game development with C++"
(VS Community 2026 is installed without that workload; the mod tooling expects
2022), Coffee Stain's Unreal Engine 5.6.1-CSS, Wwise 2025.1.6.9117, and the SML
starter project.

## Progress (Dec 28, 2026)

- Stage A done with `anthropic/claude-sonnet-5-5` only (local model and side-by-side bench
  postponed by Steve). `--tools simple`: 8/8 bench passes at ~11k tokens/run; full: 9/10 at
  ~107k (Wire failed once at the 30-step cap). Crew test worked. Fix committed: `drop_params=True`
  in `agent/sfagent/llm.py` (Sonnet 5.5 rejects temperature 0.2).
- Stage B: VS 2022 17.14 (SML.vsconfig + .NET 4.8.1 SDK, MSVC 14.38) installed; UE 5.6.1-CSS
  installed at `C:\Program Files\Unreal Engine - CSS`; Wwise 2025.1.6.9117 at
  `C:\Audiokinetic\Wwise2025.1.6.9117` (Game Core not downloadable for Steve's account: skipped).
- SML starter project at `C:\Modding\Satisfactory\SatisfactoryModLoader` (dev, SML 3.12.1), Wwise
  integrated, sound banks generated. `Mods\SatisfactoryMCP` is a junction to this repo.
- `FactoryEditor Win64 Development` builds, SatisfactoryMCP included, no warnings. Build with
  `-MaxParallelActions=8`: the default parallelism ran the 31 GB PC out of memory. The user NuGet
  config had no sources; nuget.org was added (UBT plugins need it).
- Alpakit: package only the Windows target (Linux server needs a toolchain we don't have). SML and
  SatisfactoryMCP are installed in the Steam game's `FactoryGame\Mods`.
- Stage C: `/health` OK, token from `Mods\SatisfactoryMCP\mcp_token.txt`. Steve's Creative save uses
  Advanced Game Settings No Build Cost and No Power. First bot-built line with ingots in storage.
- Learned in the real game (the pretend game hid these):
  - the belt is "Conveyor Belt Mk.1" (with a dot); "Mk1" matches nothing;
  - `get_resource_nodes` returns 600+ unsorted nodes and the list gets cut off;
  - a 2-machine line's splitter often fails on uneven ground ("Must be built on a lift");
  - `get_machine_status` now reports producing, productivity, hasPower, storedItems and noPower
    (needs the mod rebuilt with Alpakit; the game must be closed so the DLL can be replaced).
- Steve's wish (Dec 28): the bot plays within the game's rules (tech tree, resources, power) and
  tells him in game what is needed. Built as "fair play", on by default (mcp.ini fair_play=false
  turns it off): see agent/README.md. The mod reads game managers through reflection only.
  Pop-up when blocked, chat for progress, bot uses the player's inventory only (fetching from
  storage is a possible next step). Power line cost is approximated as Cable per started 25 m.
- Power planning (Dec 28): every line gets a local power pole (two for 3-machine lines), wired to the
  nearest powered connector with a free slot; long runs get poles; poles and Cable are in the up-front
  cost check. Mod: power_check reports free slots, powered poles and wireMaxM; wire/wire_chain refuse
  over-long spans and full connectors in fair play. The pretend game gives machines 1 slot (a guess;
  the real game reports its own numbers).
- Real save confirmed: wireMaxM 100, machines and HUB burners take 1 power line each. The mod picked the
  lift-mounted splitter twin (Recipe_...SplitterLift_C), causing "Must be built on a lift"; fixed.
- To Do list (Steve's wish): the game's To Do list is the shopping list (UFGShoppingListComponent),
  recipe entries with amounts, no free text. New `todo` tool; blocked jobs short on materials put their
  buildings on it (mode ensure), built ones come off (mode remove). Unlocks and power stay in the pop-up.
- Steve chose: with Splitter/Merger locked, build_production_line falls back to a 1-machine line.
- Dev cycle: `scripts\dev_cycle.ps1` runs tests, saves and closes the game (mod tool save_game),
  repackages like Alpakit (RunUAT PackagePlugin, same args), starts the game and loads the newest
  "MCP test" save (Steam start, then mod tool load_game; a direct exe start loses the args), runs read-only checks and the no-model iron line
  job, and pushes only with -Push. Steve allowed save+close, the MCP test save and the job without asking.
- Early game (Steve's idea; mining and portable miners within 300 m of the player, benches 100 m): mod tools hands (timed hand mining via the game's
  ExtractResourceAndGiveToPlayer, hand crafting at a bench at manual craft time) and portable_miner.
- Steve's framing (Dec 28): the bot is an experienced player who listens, advises how to build, then helps
  carry it out. advisor.py + crew: plan in chat, "do it / do 1 / no". The real mod now reads and sends chat
  (get_chat_messages numbers messages as it first sees them; send_chat_message).
- First real chat with Rusty (Dec 28) went badly: Rusty answered pop-up echoes as orders (loop), "collect ..."
  went to the model, and builds failed on claim_area (not in the real mod). Fixed: only type=player lines are
  orders; "collect from the miners" / "collect the nearby resources" run at once with no model; no claim tool = no claim.

- Rebuild + playtest (Dec 28, Steve: "rebuilding setups is a very integral part of the game"): lines a bot builds
  are kept in patterns/lines.json; "Rusty, rebuild that line" (plan, then "do it") takes down only its own pieces
  (dismantle refunds like the build gun) and builds again. "Rusty, build an iron ingot line" needs no model.
  Playtest: `scripts\dev_cycle.ps1 -Playtest` (or agent/scripts/playtest.py) plays the player's side, checks
  replies/lines/refunds, screenshots the game window only, then reloads the save. Lines turn to the flattest
  direction (mod now really applies yaw). A tool call during a world load crashed the game once; fixed in the mod.

- Screw lines (Dec 28): build_production_line chains any single-input part back to its ore. Screws: 1 smelter
  -> 2 rod -> 3 screw constructors = 120/min (Kibitz guide in the knowledge base, Modeler rates); without
  Splitter/Merger (Tier 1 "Logistics") 1 -> 1 -> 1 = 40/min. "Rusty, I need a screw line" needs no model.
- Playtests reload the save at the end, so anything Steve does in game meanwhile is lost: ask Steve before
  running one while he is playing.

- Overnight Dec 28-29 (Steve asleep, No Power + No Build Cost on): Rusty built 7 working lines in "MCP test_overnight"
  (screw 1-2-3, cable, iron plate, copper ingot, concrete, iron rod on a foundation pad) and 3 foundation slabs.
  Learned in the real game: the mod must ask the game about No Build Cost (it charged anyway); splitters/mergers
  aren't factories (machine status missed them) and face 90 degrees off machines; constructor ports +-3 m;
  hand-mining deposits are listed as nodes (now kind=deposit); Portable Miners block nodes; get_resource_nodes
  needs limit=1000; forcing a yaw must keep pitch/roll (sloped nodes); a 1 m foundation's top is flat_z + 0.5;
  ground probes hit buildings. Lines on uneven ground go on a foundation pad. One Pure iron node at (-2274,-1189)
  refuses miners after a forced take-down (unexplained). Never confirm a rebuild plan unread: once a blind
  "do it" took down part of Steve's line (restored from a save). Log: devcycle/overnight_log.txt.

- Dec 29 with Steve playing (No Power + No Build Cost): Rusty puts the inventory into containers ("put everything in
  storage"; mod stash tool) and fetches from containers within 300 m ("collect wire"; stash take; the To Do plan
  takes from storage first). Rusty watches milestones/research every 30 s (unlocks, tips, next-milestone lines).
  Conveyor lifts: mod build top_z; a lift's bottom opening faces its local +x (turn it yaw-90 from the line), the
  game moves it ~2 m, and with both openings free a belt snaps to the top, so belt the top first. A belt left loose
  by rebuilding its machine keeps the other machine's opening "connected" (the mod now says what to). Splitter and
  merger side openings are numbered the same at any yaw: pick by side, not number (side belts crossed). A Mk.1 belt
  carries 60/min: a last stage making more gets a container per machine. Base screw setup: Pure iron node -> lift
  up a 28 m cliff -> splitter -> two 1-2-3 lines (240 Screws/min at the Mk.1 belt limit). A hand-mining deposit
  can share a node's spot (skip kind=deposit). Never dismantle by a broad filter: belts are found by their start point.
  Removed lightweight foundations keep their collision until the save is reloaded (ground probes still hit them).
  "A line here" = the node nearest the player (150 m), picking up Portable Miners on it (mod portable_miner pickup).
  Gentle slopes over 3.5 m: the line follows the ground (no pad); a too-steep last belt rebuilds the box level.

- Steve (Dec 29): "I want you and rusty to feel comfortable in tearing down and rebuilding factories in the name of
  efficiency" and "talk rusty through as much of it as you can": rebuild freely (backup save first: "MCP before
  rebuild"), and give Rusty the orders in chat (scripts/overnight.py with IF guards) rather than calling macros.
  Tier 2 automated near the base: Pure iron node (-1525,-458) plate line + Reinforced Iron Plate Assembler on a walled
  floor; node (-1667,-266) rod line + Rotor Assembler (walled floor); concrete line at (-1290,-395); copper wire ->
  cable at (-1480,-302); lifted screw lines at the base. Mod tool milestones lists tier costs.
  Learned: a hand-mining rock on a node blocks the miner ("Invalid placement") until mined away; Basic Wall at yaw 0
  runs north-south; foundations can float, so a node on a rock gets a floor at the miner's height; never put items in
  a box whose output feeds something (an emptied Assembler input box got Limestone).

- Long belts (Dec 29 evening, `sfagent/belts.py`, Rusty: "belt screws to the reinforced plate assembler"): the route
  is planned on a 2 m height map (mod tool ground_grid), cut into hops of up to 36 m. Since Dec 29 late (Steve: "belts
  can be continuous") each hop is one belt straight on from the last, loose end on a pole: build_belt makes the
  hologram's snapped start the old belt's loose end, so the game's Construct joins them (result: joinedStart). Tested
  in game: joinedStart true. A Conveyor Merger on the ground is only the fallback; a lift hangs from a merger's output at a cliff (down: the lift's base is at the top). Built:
  plateau screws -> RIP Assembler screw box (360 m); Rotor rod box -> splitter -> Modular Frame rod box (290 m).
  Learned the hard way: belts ending free on poles are NOT joined by the game when the next belt starts there; joining
  them via AFGBuildableSubsystem Remove/AddConveyor crashed the factory tick (removed, never do it again). A merger
  put down on a belt splices itself in (it took the Rotor's screw belt once): check the spot first. A splitter put on
  a box's output belt left the box's half unjoined: rebuild that short belt from the box.

## Next stages, in order

### Stage A: models and benchmark (Steve chose "both, then benchmark")

1. Local model. Suggest one current tool-calling model that fits in 12 GB
   with room to spare (7B to 14B; check https://ollama.com/search?c=tools).
   Tell Steve its download size and wait for his yes, then `ollama pull` it.
   With the game running at the same time, a smaller model leaves the game
   more video memory; say so if it matters.
2. Cloud model. Ask Steve which provider. He sets the key himself as a user
   environment variable (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY` or
   `GEMINI_API_KEY`), then opens a new terminal. Check only that the variable
   is set (`if ($env:ANTHROPIC_API_KEY) { "set" }`), never its value.
3. Smoke test each model in the pretend game (start it first with
   `sfagent pretend-game --port 8898 --token demo`):

   ```
   sfagent run --model ollama_chat/<local model> --tools simple --token game=demo --max-steps 15 --goal "Build a working iron ingot line and confirm ingots reach storage"
   sfagent run --model <provider>/<cloud model> --tools simple --token game=demo --max-steps 15 --goal "Build a working iron ingot line and confirm ingots reach storage"
   ```

   If `ollama_chat/` misbehaves with tool calls, try `ollama/`.
4. Benchmark. It runs its own in-process pretend game, so nothing else needs
   to be running:

   ```
   sfagent bench --model ollama_chat/<local model> --model <provider>/<cloud model> --toolset both --repeat 2
   sfagent bench-report
   ```

   Paste the report table into the summary for Steve. Note which model and
   toolset got the most output per token, and any scenario a model failed.
5. Try the crew once in the pretend game:

   ```
   sfagent crew --bot Rusty=ollama_chat/<local model> --bot Sparky=<provider>/<cloud model> --tools simple --token game=demo
   sfagent say "Rusty, build an iron ingot line" --as Steve --token game=demo
   sfagent say "Sparky, slab mode 2" --as Steve --token game=demo
   ```

### Stage B: modding tools for the real mod (big downloads, ask first)

Follow the current guide at https://docs.ficsit.app (Development > Beginner's
Guide), which is the source of truth for versions. In outline:

1. Visual Studio 2022 with "Game development with C++" plus the extra
   components the guide lists. It can sit next to VS 2026.
2. Steve links his GitHub account to Epic Games and joins the EpicGames
   organization so he can download Coffee Stain's engine build. That is his
   step; walk him through it.
3. Install Unreal Engine 5.6.1-CSS and Wwise 2025.1.6.9117 as the guide says.
4. Clone the SML starter project, put this repo's plugin in its `Mods` folder
   as `SatisfactoryMCP`, generate project files and build with Alpakit.

### Stage C: first real run

Install the built mod with SML (ficsit.app mod manager or Alpakit's copy to
game), start a Creative save, check `http://127.0.0.1:8898/health`, then point
`sfagent run` at the real game with the token from `mcp_token.txt`
(`--token-file`). Start with `--tools simple` and a small goal.

## After that (from docs/COMPANIONS.md)

The C++ companion work: chat first (read and send in-game chat, the way
FicsitRemoteMonitoring does), then area claims, bot inventories and bodies, and
the recording hook for watch-me-play. Check which foundation class
"Foundation" maps to in the real game and its real concrete cost.
