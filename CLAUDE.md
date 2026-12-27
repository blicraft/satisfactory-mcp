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
  still to do), WATCH_ME.md, SLABS.md, YOUTUBE_LEARNING.md.

## Steve's standing wishes for this project

- Use as few tokens as possible. Prefer `--tools simple`, whole-job macros and
  the no-model fast paths (saved patterns, slab mode) over step-by-step play.
- Production math: use the Satisfactory Modeler, not a calculator of our own.
- Bots should act like other players he can coordinate with through chat.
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
