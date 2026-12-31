# Progression plan for Steve's save

Recipes, milestone costs, research and power below were read on Dec 30 from the game's own data file
(`CommunityResources/Docs/en-US.json`), not from memory. Check final line sizes in the Satisfactory Modeler.
Progress, stock and nodes were read from the running save the same evening.

## The one thing to do first

**Buy Advanced Steel Production (Tier 4).** It unlocks Stator, Motor, Encased Industrial Beam and Automated Wiring.
Phase 2 needs 100 Automated Wiring, so **Phase 2 can't be finished without it**. Two Assemblers in tower 2 stand idle
with no recipe for the same reason.

| Needs | Have in the depot |
|---|---|
| 100 Modular Frame | 1098 |
| 200 Rotor | 1444 |
| 500 Concrete | 26,814 |
| 100 Steel Pipe | done: in Steve's inventory |

The pipe came from tower 2's pipe Constructor, which had filled up. It now feeds a box at (-1085, -470, 223.5).
**After the milestone is bought:** belt that box's output (-1081, -470, 224.5) to the free merger input at
(-1110, -497.5, 224.5), and set Stator and Automated Wiring on the Assemblers at (-1096, -484.5) on floors 235.5 and 247.5.

## Where the save stands (Dec 30)

- **Space Elevator Phase 2:** Smart Plating 1000/1000, Versatile Framework 0/1000, Automated Wiring 0/100.
- **Milestones open in Tiers 3-4:** Enhanced Asset Security, Advanced Steel Production, Logistics Mk.3, FICSIT Blueprints,
  Expanded Power Infrastructure, Hypertubes. Coal Power, Basic Steel and Vehicular Transport are done.
- **Settings:** No Power and No Build Cost are on.
- **Lines** (box in brackets):

| Item | Where | Full speed | Box |
|---|---|---|---|
| Iron Rod | tower (-1884, -308) | 120/min | (-1767, -283) |
| Iron Plate | tower (-1940, -292) | 80/min | (-1667, -344) |
| Reinforced Iron Plate | tower (-1572, -468) | 10/min | floor 3, (-1537, -457) |
| Wire | line (-1480, -302) | 60/min | (-1543, -302) |
| Concrete | line (-1334, -352) | 15/min | (-1302, -352) |
| Versatile Framework | tower 1 (-1092, -1272) | 5/min | (-1072, -1240) |
| Versatile Framework, Automated Wiring | tower 2 (-1116, -500) | 5 and 2.5/min | in the tower |

- **Depot** at (-1125, -1250): 51.9k Screws, 40.7k Wire, 26.8k Iron Plate, 26.8k Concrete, 19.8k Iron Rod, 14.9k Iron
  Ingot, 12.5k Cable, 4.1k Copper Ingot, 2857 Reinforced Iron Plate, 1444 Rotor, 1098 Modular Frame, 67 Smart Plating,
  38 Versatile Framework.

## What to do next, in order

1. **Finish Enhanced Asset Security**, since it's nearly paid: 35 Reinforced Iron Plate and 172 Wire to go, both in the
   depot. It only unlocks the Xeno-Basher, but a HUB milestone in progress is quickest to just finish.
2. **Advanced Steel Production**, as above.
3. **Finish Phase 2.** It opens Tiers 5 and 6.
   - 1000 Versatile Framework needs 500 Modular Frames and 6000 Steel Beams: 100 minutes with both towers at 5/min, once both run.
   - Tower 2 is about to stop: about 780 Iron Ore and 42 Modular Frames were left. Refill both. The depot has only 200
     ore, so it needs an ore source: 500 Versatile Framework from one tower takes about 12,000 ore.
   - Tower 1 had stopped because its iron ore belt was broken near (-1140, -1305). The other Claude session replaced it on Dec 30.
     It has its own iron and coal; alone it makes 1000 in 200 minutes.
   - 100 Automated Wiring needs 100 Stators and 2000 Cable (300 Steel Pipe and 800 Wire for the Stators): 40 minutes once
     unlocked. Then set the recipes on tower 2's two idle Assemblers.
   - Nothing carries either product to the elevator yet: belt it, or carry it.
   - Then, from stock and spare steel: **Logistics Mk.3** (200 Steel Beam, 200 Steel Pipe, 400 Reinforced Iron Plate) for
     Mk.3 belts at 270/min, and **FICSIT Blueprints** (100 Modular Frame, 200 Steel Beam, 500 Cable, 1000 Concrete).
4. **Build Motor and Encased Industrial Beam** while the Versatile Framework runs; the first oil milestone needs both.
5. **Tier 5 Oil Processing**, then **Tier 6 Industrial Manufacturing** (the Manufacturer). Everything in Phase 3 waits
   on these two.

## Tiers 5 and 6

| Milestone | Cost | Unlocks |
|---|---|---|
| T5 Oil Processing | 50 Motor, 100 Encased Industrial Beam, 500 Steel Pipe, 500 Copper Sheet | Oil Extractor, Refinery, Plastic, Rubber, Fuel, Circuit Board |
| T5 Fluid Packaging | 200 Plastic, 400 Steel Beam, 1000 Copper Sheet | Packager |
| T5 Petroleum Power | 100 Motor, 100 Encased Industrial Beam, 200 Rubber, 200 Plastic | Fuel-Powered Generator |
| T5 Logistics Mk.4 | 200 Rubber, 300 Encased Industrial Beam, 400 Modular Frame | Mk.4 belts, trucks |
| T5 Jetpack | 50 Motor, 1000 Cable, 1000 Iron Plate | Jetpack |
| T6 Industrial Manufacturing | 200 Motor, 200 Modular Frame, 400 Plastic, 1000 Cable | Manufacturer, Computer, Heavy Modular Frame, Modular Engine, Adaptive Control Unit |

Shortest path to the Manufacturer: 250 Motor, 100 Encased Industrial Beam, 500 Steel Pipe, 500 Copper Sheet,
400 Plastic, 200 Modular Frame and 1000 Cable. One Motor Assembler (5/min) takes 50 minutes for the Motors, so Motor is
the bottleneck.

**Phase 3** (from memory; the game shows it only once Phase 2 is delivered): 2500 Versatile Framework, 500 Modular Engine
and 100 Adaptive Control Unit.

**Oil is far away.** The nearest crude oil is about 1.2 km from the HUB:
- east on the high ground: Pure at (-432, -65, 251), with Normal nodes at (-438, -84) and (-418, -99) beside it. Three nodes
  together, 250 m up;
- north-west near sea level: Normal at (-2325, 628, -17).

The eastern group is the better factory site. Ship plastic and rubber back, not oil.

## Recipes (per machine, per minute)

| Product | Machine | In | Out |
|---|---|---|---|
| Steel Ingot | Foundry | 45 Iron Ore, 45 Coal | 45 |
| Steel Beam | Constructor | 60 Steel Ingot | 15 |
| Steel Pipe | Constructor | 30 Steel Ingot | 20 |
| Stator | Assembler | 15 Steel Pipe, 40 Wire | 5 |
| Rotor | Assembler | 20 Iron Rod, 100 Screws | 4 |
| Motor | Assembler | 10 Rotor, 10 Stator | 5 |
| Encased Industrial Beam | Assembler | 18 Steel Beam, 36 Concrete | 6 |
| Modular Frame | Assembler | 3 Reinforced Iron Plate, 12 Iron Rod | 2 |
| Copper Sheet | Constructor | 20 Copper Ingot | 10 |
| Plastic | Refinery | 30 Crude Oil | 20, + 10 Heavy Oil Residue |
| Rubber | Refinery | 30 Crude Oil | 20, + 20 Heavy Oil Residue |
| Fuel | Refinery | 60 Crude Oil | 40, + 30 Polymer Resin |
| Residual Fuel | Refinery | 60 Heavy Oil Residue | 40 |
| Circuit Board | Assembler | 15 Copper Sheet, 30 Plastic | 7.5 |
| Computer | Manufacturer | 10 Circuit Board, 20 Cable, 40 Plastic | 2.5 |
| Heavy Modular Frame | Manufacturer | 10 Modular Frame, 40 Steel Pipe, 10 Encased Industrial Beam, 240 Screws | 2 |
| Modular Engine | Manufacturer | 2 Motor, 15 Rubber, 2 Smart Plating | 1 |
| Adaptive Control Unit | Manufacturer | 5 Automated Wiring, 5 Circuit Board, 1 Heavy Modular Frame, 2 Computer | 1 |

- A Refinery with a full byproduct stops. Heavy Oil Residue needs somewhere to go: Residual Fuel or Petroleum Coke.
- Modular Engine uses Smart Plating again, so resume the paused Smart Plating machines for Phase 3.

## Factories to build, with specs

Specs use the `FRESH` format in `agent/sfagent/factory.py`: one entry per floor.

### 1. Encased Industrial Beam, 6/min (easiest)
Take the concrete from the depot: 100 beams need 600, and 26.8k is there. No limestone line needed.

It needs 72 Steel Ingot/min: 72 iron ore and 72 coal.
```
[{"groups": [{"cls": "Foundry", "product": "Steel Ingot", "n": 2, "in": ["ore", "coal"], "out": "steel"}]},
 {"groups": [{"cls": "Constructor", "product": "Steel Beam", "n": 2, "in": ["steel"], "out": "beam"}]},
 {"groups": [{"cls": "Assembler", "product": "Encased Industrial Beam", "n": 1, "in": ["beam", "concrete"], "out": "eib"}]}]
```
The first draft had 3 Foundries feeding 4 Beam Constructors. Those need 240 Steel Ingot/min and 3 Foundries make 135.

**Code needed:** `fresh` takes one ore stream. This needs coal as a second one (reuse the ground splitter rows in
`steel()`) and a box input for concrete, like tower 2's boxes.

### 2. Motor, 5/min
Two towers joined by belts are simpler than one with three ores.
- **Rotor tower, one Pure iron node:** 10 Rotor/min needs 112.5 Iron Ingot/min of the node's 120. 4 Smelters, 8 rod
  Constructors (7.5 needed), 7 screw Constructors (6.25), 3 Rotor Assemblers (2.5).
- **Stator and Motor tower:** 10 Stator/min needs 30 Steel Pipe (45 ore, 45 coal: 1 Foundry, 2 pipe Constructors) and
  80 Wire (40 copper ingots: 2 Smelters, 3 wire Constructors), then 2 Stator Assemblers and 1 Motor Assembler.
- **Quick version for the first 50 Motors:** feed Rotor and Stator Assemblers from boxes of depot rods, screws and wire.
  50 Motors need 100 Rotors (500 rods, 2500 screws) and 100 Stators (300 pipe, 800 wire). Only pipe has to be made.
```
[{"groups": [{"cls": "Assembler", "product": "Rotor", "n": 3, "in": ["rod", "screw"], "out": "rotor"}]},
 {"groups": [{"cls": "Assembler", "product": "Stator", "n": 2, "in": ["pipe", "wire"], "out": "stator"}], "carry": ["rotor"]},
 {"groups": [{"cls": "Assembler", "product": "Motor", "n": 1, "in": ["rotor", "stator"], "out": "motor"}]}]
```
**Code needed:** boxes as the source of floor 1's streams. That one feature serves this, the concrete above and Heavy
Modular Frame.

### 3. Heavy Modular Frame, 2/min (after Industrial Manufacturing)
One Manufacturer needs 10 Modular Frame (5 Assemblers), 40 Steel Pipe (2 Constructors), 10 Encased Industrial Beam
(2 Assemblers) and 240 Screws (6 Constructors) a minute. Feed it from boxes at first.
```
[{"groups": [{"cls": "Manufacturer", "product": "Heavy Modular Frame", "n": 1, "in": ["mf", "pipe", "eib", "screw"], "out": "hmf"}]}]
```
**Code needed:** the Manufacturer has 4 inputs and isn't in `PORT_IN`, `PORT_OUT` or the row spacing. Its port positions
have to be measured on a placed one, and none can be placed before Tier 6.

## Power, for when No Power is turned off

| Building | Makes | Uses |
|---|---|---|
| Biomass Burner | 30 MW | biomass |
| Coal-Powered Generator | 75 MW | 15 Coal/min, 45 m3 Water/min |
| Fuel-Powered Generator | 250 MW | 20 m3 Fuel/min |

Draw in MW: Constructor and Smelter 4, Miner Mk.1 5, Assembler 15, Foundry 16, Refinery 30, Oil Extractor 40,
Manufacturer 55. The rod tower (12 machines and its Miner) needs 53 MW and the plate tower 37 MW.

## MAM research worth doing

| Research | Cost | Why |
|---|---|---|
| Caterium, Caterium Ingots, Quickwire | 10 ore, 50 ore, 50 ingots | start of the chain; a Pure node is at (-1785, -798) |
| AI Limiter, then Smart Splitter | 200 Quickwire, 50 Copper Sheet; then 10 AI Limiter, 50 Reinforced Iron Plate | splitters that send overflow on |
| Blue Power Slugs, Overclock Production | 1 slug; then 1 Power Shard, 50 Iron Plate, 50 Wire | run Miners over 100% |
| Quartz, Crystal Oscillator, Priority Merger | 10 and 20 quartz; 100 Quartz Crystal, 50 Reinforced Iron Plate; 15 oscillators, 100 Reinforced Iron Plate | merge lines without blocking |
| Compacted Coal, Turbofuel | need hard drives | later, for power |

The mod has no tool that lists finished MAM research, so check the MAM for what's already done. The depot holds 2 Blue
Power Slugs, 2 Mercer Spheres and a Somersloop, and you carry another Blue Power Slug: enough to start the slug research.

## Chat orders Rusty should handle without the model

| Steve says | Goes to |
|---|---|
| "make motors", "build a motor line", "I need 50 motors" | `build_factory` Motor (new) |
| "make encased industrial beams", "... encased beams" | `build_factory` Encased Industrial Beam (new) |
| "make this bigger", "make the rod line bigger" | `efficient`; today it needs both "pure" and "efficient" in the sentence |
| "refill the ore boxes", "top up tower 2" | new: move items from the depot to a named box |
| "what's left for the elevator", "how is phase 2 going" | `quota` counts, answered in chat |

## Gaps in Rusty

1. **Box-fed towers.** Unlocks Motor, Encased Industrial Beam and Heavy Modular Frame.
2. **A second ore stream in `fresh`**, reusing `steel()`.
3. **Refilling boxes**, so tower 2 doesn't stop.
4. **Outputs into the Space Elevator** (belt inputs at x -1773..-1767, y -437 and -477), not only into a box.
5. **Manufacturer support**, once one can be placed.
6. **Reading MAM research:** the mod can't list what's done.
7. **Fluids:** no Oil Extractor, Refinery or pipe support at all. This is the biggest gap for Tier 5.
