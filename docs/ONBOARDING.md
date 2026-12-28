# Onboarding a bot (design, not built yet)

ADA walks a new pioneer through the game one task at a time: do this, I'll
check it, now the next thing. A new bot should start the same way. In a short
guided first session you set your rules, show it how you like things built,
and watch it do each piece once while the mod checks the result. When the
session ends, the bot knows your world, has your patterns saved, and has shown
it can do each step before it is trusted with whole jobs.

```
Rusty:  Hi Steve, I'm Rusty. Before I build anything on my own, let's go
        through a few steps together. First, the house rules.
Rusty:  Where may I build? Stand in the middle of the area and say "here",
        or say "anywhere".
you:    here, 300 m
Rusty:  Got it: within 300 m of this spot. Anything I must never touch?
you:    the HUB and the train yard
Rusty:  Noted. How much may I spend from your inventory without asking, per job
        and per hour?
you:    100 iron plates a job, 300 an hour
Rusty:  Thanks. Step 1 of 6: mine some iron. Show me one miner on an iron node:
        say "watch me", build it, then say "done".
        ...
Rusty:  Checked: a Miner Mk.1 on the Normal iron node, 60 ore/min. Saved as
        "your miner". Now I'll place one myself on the next node. OK?
you:    ok
Rusty:  Done, and checked: producing 60 ore/min. Step 1 complete.
```

## How it works

Onboarding is a list of **steps**. Each step has:

- **What to show:** you do it once while the bot watches, so it saves your
  way of doing it as a pattern (see [WATCH_ME.md](WATCH_ME.md)). This part is
  optional: with "skip, just do it", the bot uses its own default instead.
- **What the bot does:** it repeats the step itself, somewhere else.
- **A check the mod can verify:** a test of real game state, never the
  bot's own claim. If the check fails, the bot says what is wrong, and you can
  show it again, let it retry or skip the step.
- **What it unlocks:** once the bot passes the step, it may use the matching
  macro without asking.

Steps run in the order below, but steps your save is already past can be
skipped. For example, in a save where coal power already runs, step 5 becomes
"show me your grid". Everything follows fair play: the bot only uses what your
save has unlocked and your inventory can pay for. When it can't do a step, it
shows the usual pop-up listing what is needed.

## House rules, set first

Saved per bot in a small file (`bots/<name>.json`), editable, shown with
"Rusty, rules":

| Rule | Example | Enforced by |
|---|---|---|
| Build area | within 300 m of a spot, or a list of areas | the area-claim tools: a job outside it is refused before anything is placed |
| No-touch zones | the HUB, the train yard (spot and radius) | the same check; `dismantle` stays off as it is now |
| Spending limits, per job and per hour | 100 Iron Plate a job and 300 an hour, or "ask over 50 of anything" | the fair-play pre-flight: a job that costs more than the job limit, or would take the last hour's spending over the hourly limit, asks you first. Spending is logged per bot to count the hour |
| Power budget | at most 30 MW without asking | the pre-flight's power check |
| Chat level | quiet (pop-ups only when blocked) or chatty (progress in chat) | the bot's messages |

## The steps

The first run covers the early game and reuses tools that already exist where
it can.

| # | Goal | You show (optional) | The bot does | Check (mod tools) | Unlocks |
|---|---|---|---|---|---|
| 1 | Mine iron | one miner on a node | one miner on another free node | `get_machine_status`: miner `producing`, ore going out | placing miners |
| 2 | Smelt it | belt the miner to a smelter, set Iron Ingot | the same at its own miner | smelter `producing`, recipe Iron Ingot | belts, `set_recipe` |
| 3 | Store it | a storage container at the end | the same | storage `storedItems` has Iron Ingot and is growing | `build_production_line` for iron |
| 4 | Power it | a pole by the machines, wired to the grid | its own pole and wires | `power_check`: on a circuit with a running generator; `hasPower` true | wiring, `wire_chain` |
| 5 | Make power | fuel the HUB's biomass burners, or build a generator | fuel a biomass burner, or a coal generator on coal and water once unlocked | `get_progress`: spare MW went up (biomass burners count) | power builds |
| 6 | A product line | iron plate or wire, your layout | the same line elsewhere | `summarize_area`: output at the target rate | `build_pattern` with your saved patterns |

After step 6 the bot is **onboarded**: chat jobs like "Rusty, build an iron
ingot line" run straight away, within your rules. Later steps can be added the
same way (oil, trains), each unlocking the matching jobs.

## Trust levels

What the bot may do follows what it has shown:

- **New:** it can look around, answer questions and send you pop-ups.
  Building happens only inside an onboarding step.
- **Learning:** it may use the pieces it has passed (miners, belts, wiring)
  when you ask, and it asks before each whole job.
- **Onboarded:** whole-line jobs and patterns run without asking, within the
  house rules. Over the spending or power limit it still asks.

"Rusty, back to learning" lowers its level; finishing a step raises it. Each
bot has its own level, so a new bot starts as **New** even when others are
onboarded. Onboarding is done once per bot, not once per save: in a new save
an onboarded bot keeps its level, house rules and patterns. Fair play still
checks the new save's own unlocks, inventory and power on every job.

## Tokens

Each step check is plain Python calling mod tools, with no model. The chat
script is fixed text. A model is needed only to understand free-form answers
("here, 300 m"), and a short parser handles the common ones first. The
whole first session should cost about as much as one or two `--tools simple`
runs (around 10k to 20k tokens).

## What exists and what is missing

Already there: fair-play checks and pop-ups, `get_progress`,
`get_machine_status` with `producing`, `hasPower` and `storedItems`,
`power_check` with free slots and powered poles, the whole-line macro, area
claims and patterns in the pretend game, and crew chat commands.

Still to build:

1. **The recording hook in the real mod.** "Watch me" works only in the
   pretend game today (see [WATCH_ME.md](WATCH_ME.md)). Until it exists, the
   "you show" part can't save your pattern in the real game. The steps still
   work with the bot's default layouts, and the checks are the same.
2. **Chat in the real mod.** The bot talks through `notify_player` today, but
   it doesn't read your chat replies yet (see [COMPANIONS.md](COMPANIONS.md)).
   Until then, answers would go through `sfagent say` or a small prompt in the
   terminal.
3. **Area rules in the real mod.** Claims and no-touch zones exist only in
   the pretend game. A first version can enforce them in Python before any
   build call.
4. **The onboarding runner** (`sfagent/onboarding.py`): the step list, the
   checks, saving progress and trust level per bot, and the chat script.
   Plus tests in the pretend game: each step passes when done right, and fails
   with a clear reason when not.

## Decided with Steve (Dec 28, 2026)

- A new save does not need onboarding again: level, house rules and patterns
  carry over (fair play still checks each save's unlocks, inventory and power).
- Spending limits apply both per job and per hour.
- The HUB's biomass burners count for step 5 (making power).
