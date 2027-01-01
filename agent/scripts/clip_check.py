"""Every belt in the factory against every foundation tile, two ways (Dec 31): the exact checker written in Blood
(tools/belt-clips) and the mod's own find_clipping. Read-only.

  python scripts/clip_check.py TOKENFILE [belt-clips.exe] [scene.json]

belt_clips.py --export only knows the lines in patterns/lines.json; this takes each belt piece from conveyor_network.
The Blood checker takes a belt as a straight run between two points, so each belt is handed over as the short stretches of
its real path (conveyor_network shape). With a mod that doesn't give the path, a belt with corners is judged on its shortcut.
"""
import json
import math
import subprocess
import sys
from pathlib import Path

sys.path[:0] = ["scripts", "."]
from game_check import connect

HERE = Path(__file__).resolve().parents[2]


def xyz(p):
    return (float(p["x"]), float(p["y"]), float(p["z"]))


def ends(call, net):
    """[(from node, to node, start, end, path)] for each belt piece (lifts left out); path without the ends' first and last 1.2 m,
    where a belt meets its machine and the game doesn't look either."""
    nodes, ports, out = net["nodes"], {}, []
    def way_in(to, frm):
        if to not in ports:
            n = nodes[to]
            ms = call("get_machine_status", near_x=n["x"], near_y=n["y"], near_z=n["z"], radius_m=1.5, limit=10).get("machines", [])
            m = min(ms, key=lambda m: math.dist(xyz(m), xyz(n)), default={})
            ports[to] = [c for c in m.get("connections", []) if c["dir"] == "in" and c.get("peer")]
        c = min(ports[to], key=lambda c: math.dist(xyz(c["peer"]), xyz(nodes[frm])), default=None)
        return (c["cx"], c["cy"], c["cz"]) if c else None
    for ln in net["links"]:
        ps = ln["pieces"]
        for k, p in enumerate(ps):
            if "Belt" not in p["class"]:
                continue
            pts = [tuple(map(float, q)) for q in p.get("points", [])]
            if pts:
                out.append((ln["from"], ln["to"], pts[0], pts[-1], pts[3:-3]))
                continue
            end = xyz(ps[k + 1]) if k + 1 < len(ps) else way_in(ln["to"], ln["from"]) if ln["to"] >= 0 else None
            if end:
                out.append((ln["from"], ln["to"], xyz(p), end, [xyz(p), end]))
    return out


def main() -> int:
    _, call = connect(open(sys.argv[1], encoding="utf-8").read().strip())
    exe = sys.argv[2] if len(sys.argv) > 2 else str(HERE / "tools" / "belt-clips" / "belt-clips.exe")
    scene = Path(sys.argv[3] if len(sys.argv) > 3 else HERE / "devcycle" / "clip_scene.json")
    net = call("conveyor_network", shape=True)
    belts = ends(call, net)
    xs, ys = [b[2][0] for b in belts], [b[2][1] for b in belts]
    cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    r = math.dist((min(xs), min(ys)), (cx, cy)) + 60
    found = call("lightweight_list", x=cx, y=cy, radius_m=r)["items"]
    tiles = sorted({xyz(t) for t in found if "Foundation" in t["cls"]})
    odd = sorted({t["cls"] for t in found if "Foundation" in t["cls"] and "8x1" not in t["cls"]})
    pt = lambda p: dict(zip("xyz", p))
    parts = [(k, a, b) for k, w in enumerate(belts) for a, b in zip(w[4], w[4][1:])]
    scene.write_text(json.dumps({"belts": [{"a": pt(a), "b": pt(b)} for _, a, b in parts], "tiles": [pt(t) for t in tiles]}), encoding="utf-8")
    p = subprocess.run([exe, str(scene)], capture_output=True, text=True, timeout=60)
    if p.returncode:
        print("belt-clips failed:", p.returncode, p.stderr[:500])
        return 1
    blood: dict[int, set] = {}
    for c in json.loads(p.stdout):
        blood.setdefault(parts[c["belt"]][0], set()).add(tiles[c["tile"]])
    g = call("find_clipping", x=cx, y=cy, radius_m=r, limit=1000)
    game, other = {}, []
    for i in g.get("items", []):
        rest = [h for h in i["clipsWith"] if h != "foundation/wall"]
        if rest:
            other.append((xyz(i), i["lengthM"], [(h["atM"], h["with"]) for h in i["hits"] if h["with"] in rest]))
        if "foundation/wall" in i["clipsWith"]:
            k = min(range(len(belts)), key=lambda k: math.dist(belts[k][2], xyz(i)))
            if math.dist(belts[k][2], xyz(i)) < 1:
                game[k] = i
            else:
                print("not matched:", xyz(i))
    name = lambda n: net["nodes"][n]["class"][6:-2] if n >= 0 else "loose end"
    print(f"{len(belts)} belts, {len(tiles)} tiles{', other thicknesses: ' + ', '.join(odd) if odd else ''}; the game looked at {g.get('belts')} belts")
    print(f"foundation clips: Blood {len(blood)}, game {len(game)}, both {len(blood.keys() & game.keys())}")
    for k in sorted(blood.keys() | game.keys()):
        f, t, a, b, _ = belts[k]
        dx, dy = abs(a[0] - b[0]), abs(a[1] - b[1])
        who = "both " if k in blood and k in game else "Blood" if k in blood else "game "
        shape = "straight" if min(dx, dy) < 0.3 else "bends?"
        hit = game.get(k, {}).get("firstHit")
        print(who, shape, name(f), "->", name(t), [round(v, 1) for v in a], [round(v, 1) for v in b],
              f"{len(blood.get(k, []))} tiles" if k in blood else "", [round(hit[c], 1) for c in "xyz"] if hit else "")
    print(f"other clips (game): {len(other)}")
    for p, n, hits in other:
        print("     ", [round(v, 1) for v in p], f"{n:.0f} m", hits)
    return 0


if __name__ == "__main__":
    sys.exit(main())
