# Foundation slab mode

The bot finds open, even ground and lays large foundation slabs that hug the
terrain, so you get big flat build areas without towering platforms.

```
you:    Rusty, slab mode            (or "Rusty, slab mode 5" for five slabs)
Rusty:  On it: slab mode
Rusty:  Slab 1 of 3: 36 foundations (2304 m²) at 64,-96, level 12 m.
Rusty:  Slab 2 of 3: ...
Rusty:  Slab mode done: 3 slabs, 108 foundations, 6912 m² of build space.
```

"Rusty, stop" ends it early. Slab mode doesn't use the AI model at all, so it
costs no tokens. A model can also call the two slab tools directly, for
example "lay a 64 m slab next to the iron line".

## How it chooses where and how high

- **Where:** `find_flat_area` checks spots around you (default 48 m slabs,
  within 300 m in slab mode) and skips water, steep cliffs, buildings, existing
  foundations and other bots' claims. It picks the most even ground, closest
  first.
- **How high, terrace mode (default):** the slab is split into 32 m blocks
  (4 x 4 foundations). Each block sits one 2 m step above its own highest
  ground, so the slab steps with the land. On the pretend game's hill, a 64 m
  terrace slab sat 4.2 m above the ground on average; a single flat level sat
  6.9 m above it and had to leave 12 low cells out.
- **Flat mode:** one level for the whole slab, for when you want one big floor.
- **Holes:** cells where the ground falls more than 10 m below the level (a
  cliff or a lake) are left out rather than floating high in the air.
- **Cost:** about 5 Concrete per foundation (approximate). A bot builds what
  its own inventory pays for and reports what it couldn't.

## With the real mod

Slab mode uses tools the mod already has: `get_ground_z` to read the terrain,
`build` with `grid: 8` (world-grid snapping) and `flat_z` (one level), and
`lightweight_list` to see existing foundations. So with the player building
(no bot), it should mostly work as soon as the mod runs. To check on the real
game: which foundation "Foundation" matches in the mod's recipe search (there
are several heights and styles), and the real Concrete cost. Bots doing it
need the companion API in docs/COMPANIONS.md.

Not yet: ramps or stairs between terrace levels, walls or railings, and slab
shapes other than squares.
