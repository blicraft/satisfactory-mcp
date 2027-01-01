"""Every production machine at full potential? (Steve, Dec 30: "monitor for efficiency. Every machine should be run at
its full potential"). Read-only: lists each machine's productivity by site and why the slow ones are slow when the game
shows it (no input belted, output not belted, the box it feeds is full).

Usage (from agent/): python scripts/efficiency.py TOKENFILE [threshold=0.95] [--apply]
Writes devcycle/efficiency.txt and prints a one-line summary. The token is never printed.

--apply (Steve: "You can also underclock machines to be 100 percent efficient"): a machine that ran below the threshold
in this scan AND the last one (at least 5 game minutes earlier, readings within 10 points of each other: steady, not
still filling up) gets its clock set to what it really manages, plus 5%, through the mod's set_clock. Never when its
output is not belted or its box is full (those are problems to fix, and get reported), never while the game is paused.
Each scan is kept in ~/.sfagent/efficiency_last.json for the next one.
"""
import json
import math
import sys
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, "scripts")
from game_check import connect  # noqa: E402

MAKERS = ("Smelter", "Constructor", "Assembler", "Foundry", "Manufacturer", "Refinery", "Miner")
BOX_SLOTS = 24  # a Storage Container Mk.1 has 24 stacks


# Clocks set on purpose by the other session (box-fed towers, Dec 31): never touch them here. Coal generators aren't
# makers, so they're never in the scan.
# Box-fed MF + Rotor towers, and VF towers 1 + 2 with their Miners: their readings follow box levels (frame shortages), not real need.
HANDS_OFF = [((-1016.0, -1284.0), 45.0), ((-996.0, -1188.0), 35.0),
             ((-1085.0, -1300.0), 60.0), ((-1100.0, -485.0), 45.0), ((-1874.0, -1165.0), 30.0),
             ((-1084.0, -1164.0), 30.0)]  # phase 3 box-fed MF tower (the Motor tower at (-992,-1252) is inside the first circle)


def main() -> None:
    _, call = connect(open(sys.argv[1]).read().strip())
    args = [a for a in sys.argv[2:] if not a.startswith("--")]
    apply = "--apply" in sys.argv
    thr = float(args[0]) if args else 0.95
    last_f = Path.home() / ".sfagent" / "efficiency_last.json"
    try:
        last = json.loads(last_f.read_text())
    except (OSError, ValueError):
        last = {}
    now_rec: dict[str, float] = {}
    clocked: list[str] = []
    t0 = call("get_game_info").get("worldTimeSeconds")
    items = [i for i in call("list_buildables", max=5000).get("items", [])
             if not i.get("hidden") and any(k in i["class"] for k in MAKERS)]
    cells = defaultdict(list)  # 80 m cells, each read in one status call (at most 100 machines a call)
    for i in items:
        cells[(round(i["x"] / 80), round(i["y"] / 80))].append(i)
    seen, machines = set(), []
    for (cx, cy), its in cells.items():
        z = sum(i["z"] for i in its) / len(its)
        got = call("get_machine_status", near_x=cx * 80.0, near_y=cy * 80.0, near_z=z, radius_m=75, limit=100)
        for m in got.get("machines", []):
            key = (round(m["x"], 1), round(m["y"], 1), round(m["z"], 1))
            if key not in seen and any(k in m["class"] for k in MAKERS + ("Storage",)):
                seen.add(key)
                machines.append(m)
    boxes = {(round(m["x"]), round(m["y"]), round(m["z"])): m for m in machines if "Storage" in m["class"]}
    paused = call("get_game_info").get("worldTimeSeconds") == t0  # productivity then shows the last running state
    sites = defaultdict(list)
    for m in machines:
        if "Storage" in m["class"]:
            continue
        sites[(round(m["x"] / 60) * 60, round(m["y"] / 60) * 60)].append(m)
    lines, slow_n, total = [], 0, 0
    for (sx, sy), ms in sorted(sites.items()):
        slow = []
        for m in ms:
            total += 1
            p = float(m.get("productivity") or 0.0)
            key = f"{m['x']:.0f},{m['y']:.0f},{m['z']:.0f}"
            clock = float(m.get("clockPercent") or 100.0)
            now_rec[key] = p
            if p >= thr or m.get("paused"):
                if m.get("paused"):
                    slow.append(f"  {m['class'][6:-2]} at ({m['x']:.0f}, {m['y']:.0f}, {m['z']:.0f}): paused")
                continue
            why = []
            cs = m.get("connections", [])
            if any(c["dir"] == "in" and not c.get("connected") for c in cs) and "Miner" not in m["class"]:
                why.append("an input isn't belted")
            if any(c["dir"] == "out" and not c.get("connected") for c in cs):
                why.append("output not belted")
            for c in cs:
                pe = c.get("peer") or {}
                if c["dir"] == "out" and "Storage" in pe.get("class", ""):
                    b = boxes.get((round(pe["x"]), round(pe["y"]), round(pe["z"])))
                    if b and _full(b):
                        why.append(f"its box at ({pe['x']:.0f}, {pe['y']:.0f}) is full")
            if not m.get("recipeProducts") and "Miner" not in m["class"]:
                why.append("no recipe")
            note = ""
            prev = (last.get("machines") or {}).get(key)
            steady = (prev is not None and not paused and t0 is not None and last.get("t") is not None
                      and t0 - last["t"] >= 300 and abs(prev - p) <= 0.10)
            hands_off = any(math.dist((m["x"], m["y"]), c) < r for c, r in HANDS_OFF)
            if apply and steady and not why and p > 0.0 and not hands_off:
                want = min(100.0, max(1.0, math.ceil(clock * p + 5.0)))
                if want < clock - 2:
                    r = call("set_clock", x=m["x"], y=m["y"], z=m["z"], percent=want, radius_m=1.0)
                    if "error" not in r:
                        note = f", clock {clock:.0f}% -> {r.get('clockPercent', want):.0f}%"
                        clocked.append(key)
                        now_rec[key] = None  # its next reading starts over at the new clock
            slow.append(f"  {m['class'][6:-2]} at ({m['x']:.0f}, {m['y']:.0f}, {m['z']:.0f}): {p:.0%} at clock {clock:.0f}%"
                        + (f" ({'; '.join(why)})" if why else " (starved or backed up)") + note)
        slow_n += len(slow)
        lines.append(f"Site ({sx}, {sy}): {len(ms)} machines, {len(ms) - len(slow)} at {thr:.0%}+")
        lines += slow
    head = f"{time.strftime('%Y-%m-%d %H:%M')}: {total - slow_n} of {total} machines at {thr:.0%}+ productivity"
    if paused:
        head += " (game paused: numbers are from before the pause)"
    Path("../devcycle/efficiency.txt").write_text(head + "\n" + "\n".join(lines) + "\n", encoding="utf-8")
    if not paused:
        last_f.parent.mkdir(parents=True, exist_ok=True)
        last_f.write_text(json.dumps({"t": t0, "machines": {k: v for k, v in now_rec.items() if v is not None}}))
    print(json.dumps({"machines": total, "slow": slow_n, "paused": paused, "underclocked": len(clocked),
                      "report": "devcycle/efficiency.txt"}))


STACK = {"Screw": 500, "Screws": 500, "Wire": 500, "Concrete": 500, "Iron Plate": 200, "Iron Rod": 200, "Cable": 200,
         "Steel Beam": 200, "Steel Pipe": 200, "Modular Frame": 50, "Versatile Framework": 50, "Automated Wiring": 50,
         "Smart Plating": 50}


def _full(box: dict) -> bool:
    """Full enough to stop what feeds it: 24 stacks' worth (stack sizes as in the game, 100 for anything not listed)."""
    st = box.get("storedItems") or {}
    if isinstance(st, list):
        st = {e.get("item"): e.get("count", 0) for e in st if isinstance(e, dict)}
    slots = sum(math.ceil(n / STACK.get(k, 100)) for k, n in st.items() if isinstance(n, (int, float)))
    return slots >= BOX_SLOTS


if __name__ == "__main__":
    main()
