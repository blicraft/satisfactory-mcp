"""Take the whole map down into storage containers (Steve, Dec 30: "rebuild everything to supply 1000 versatile
framework" ... "when I ask for large rebuilds like this I expect rusty to dismantle everything, put it in containers
and rebuild from those resources" ... "yeah, everything means everything"; he chose to keep the HUB, the Space
Elevator and the Versatile Framework tower).

Every piece comes down by its own spot (never a broad filter), refunds go into containers at a depot (tower.Salvage),
Miners are never forced (a forced Miner removal broke its node). Foundations and walls are lightweight instances: they
go last and keep their collision until the save is reloaded.
"""
from __future__ import annotations

import json
import math
import re
import time
from pathlib import Path
from typing import Any, Callable

from .tower import Salvage

Call = Callable[..., dict[str, Any]]

KEEP_RE = re.compile(r"TradingPost|HubTerminal|WorkBenchIntegrated|GeneratorIntegrated|StorageIntegrated|Locker|Potty|"
                     r"Tetromino|ChristmasCalendar|SpaceElevator|Mam|ResourceSink", re.I)
ORDER = [("ConveyorBelt", 0.6), ("ConveyorLift", 1.0), ("PowerLine", 0.6), ("ConveyorPole", 0.6), ("PowerPole", 0.8),
         ("ConveyorAttachment", 1.0), ("Smelter", 1.5), ("Constructor", 1.5), ("Assembler", 1.5), ("Foundry", 1.5),
         ("Miner", 1.5), ("StorageContainer", 1.5)]
LOG = Path.home() / ".sfagent" / "clear_log.txt"


def _kept(i: dict[str, Any], keep_boxes: list[tuple[float, float, float, float]]) -> bool:
    return bool(KEEP_RE.search(i["class"])) or any(x0 <= i["x"] <= x1 and y0 <= i["y"] <= y1 for x0, y0, x1, y1 in keep_boxes)


def clear_map(call: Call, keep_boxes: list[tuple[float, float, float, float]], depot: dict[str, float],
              save_as: str = "MCP before clearing") -> dict[str, Any]:
    call("save_game", name=save_as)
    # hidden ones are the lightweight system's templates at (0, 0, -1000): dismantling one crashed the game
    items = [i for i in call("list_buildables", max=5000).get("items", []) if not _kept(i, keep_boxes) and not i.get("hidden")]
    # the lightweight tiles: look around every spot that has buildables (200 m cells), before they're gone
    cells = {(round(i["x"] / 150), round(i["y"] / 150)) for i in items}
    tiles: dict[tuple[float, float, float], dict[str, Any]] = {}
    for cx, cy in cells:
        for t in call("lightweight_list", x=cx * 150.0, y=cy * 150.0, radius_m=120).get("items", []):
            if not any(x0 <= t["x"] <= x1 and y0 <= t["y"] <= y1 for x0, y0, x1, y1 in keep_boxes):
                tiles[(round(t["x"], 1), round(t["y"], 1), round(t["z"], 1))] = t
    S = Salvage(call, depot)
    S.near = {"x": depot["x"] - 10.0, "y": depot["y"] - 10.0, "z": depot["z"]}  # Salvage adds +10
    gone, failed = 0, []
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as log:
        log.write(f"{time.strftime('%H:%M:%S')} clearing {len(items)} buildables and {len(tiles)} tiles\n")
        for key, r in ORDER:
            for i in [i for i in items if key in i["class"]]:
                name = i["class"].replace("Build_", "")[:-2]
                res = S("dismantle", x=i["x"], y=i["y"], z=i["z"], radius_m=r, name=name)
                if res.get("dismantled"):
                    gone += 1
                else:
                    failed.append(f"{name} at ({i['x']:.0f}, {i['y']:.0f}): {res.get('error')}")
            log.write(f"{time.strftime('%H:%M:%S')} {key}: {gone} down so far, {len(failed)} failed\n")
            log.flush()
        # Walls and foundations that list_buildables shows are lightweight instances too: dismantling one crashed
        # the game (Dec 30, an assertion in AFGBuildable::Dismantle). They go by lightweight_remove like the tiles.
        for i in items:
            if not any(k in i["class"] for k, _ in ORDER):
                tiles.setdefault((round(i["x"], 1), round(i["y"], 1), round(i["z"], 1)), i)
        n_tiles = 0
        for t in tiles.values():
            n_tiles += int(call("lightweight_remove", x=t["x"], y=t["y"], z=t["z"], radius_m=0.8).get("removed", 0))
        log.write(f"{time.strftime('%H:%M:%S')} done: {gone} buildables, {n_tiles} tiles, {len(failed)} failed\n")
    report = (f"Took the map down into storage containers by ({depot['x']:.0f}, {depot['y']:.0f}): {gone} pieces and "
              f"{n_tiles} foundation/wall tiles; kept the HUB, the Space Elevator and the Versatile Framework tower. "
              f"Saved first as '{save_as}'. Removed floors still block building until the save is reloaded.")
    if failed:
        report += f" {len(failed)} didn't come down: " + "; ".join(failed[:3])
    return {"report": report, "removed": gone, "tiles": n_tiles, "failed": failed, "salvage": S.boxes}
