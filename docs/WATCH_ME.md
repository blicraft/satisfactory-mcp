# Watch me play

The bot learns your way of building by watching you, then rebuilds it on its
own. A transcript of a video tells the bot what someone said; a recording of
you tells it exactly what you built, where, and how it was connected.

```
you:    Rusty, watch me
Rusty:  Watching. Build it the way you like it, then say "save that as <name>".
        (you build a miner, a smelter and storage, belt them, set the recipe, run power)
you:    Rusty, save that as iron starter
Rusty:  Saved "iron starter": 3 pieces, makes Iron Ingot, on Iron Ore. Say "build iron starter" any time.
you:    Rusty, build iron starter
Rusty:  On it: build iron starter
Rusty:  Built iron starter, making Iron Ingot.
```

## What gets recorded

Every building you place (type, position, facing, the resource node under a
miner), every belt (which output to which input), every power line, power
coming from outside the recording (your existing generator or grid), and
every recipe you set. Anything you dismantle before saving is left out.

## What a pattern is

The same pieces placed relative to an anchor, the first miner's node. When a
bot rebuilds it, it picks the nearest free node of the same resource (or a
spot you name), claims the area, walks as needed, builds the pieces in your
order, belts and wires them the way you did, runs power from the nearest
powered connector, sets the recipes, then checks that it's producing.
Patterns are small JSON files in the `patterns` folder, readable and editable.

## Tokens

"Rusty, build iron starter" with a saved pattern's exact name skips the AI
model entirely: zero tokens. Any other wording goes to the model, which sees
the list of saved patterns and can call `build_pattern` in one step.

## Limits in this first version

- Patterns are rebuilt facing the same way they were recorded (no rotation yet).
- An iron pattern goes on iron; swapping the resource and recipe is a later step.
- One recording at a time, of the human player.
- Works in the pretend game today. The real mod needs the recording hook below.

## The real mod's part (once the gaming PC is back)

The mod has to log the same events the pretend game logs: a building
finished, a belt connected (with the connectors at each end), a power line
connected, a recipe changed, a building dismantled. The likely route is the
game's buildable subsystem, which knows about every buildable as it's placed,
plus reading each new belt's and power line's two connections. Recipe changes
may need a hook on the manufacturer's set-recipe call. These need checking
against the current game's headers before relying on them. The tools the
agent expects are `start_recording`, `stop_recording` and `get_recording` in
`agent/sfagent/fakegame/companion_tools.json`.
