"""Find belts that clip foundation tiles (Dec 30). Usage: belt_clips.py TOKENFILE [N lines] [--export FILE].
Prints JSON lines. --export also saves every belt and tile checked, for the exact checker (belt-clips.exe FILE), whose
answers are positions in the file's "belts" and "tiles" lists."""
import json, math, sys
sys.path.insert(0, "scripts")
from game_check import connect
export = None
if "--export" in sys.argv:
    k = sys.argv.index("--export")
    if k + 1 >= len(sys.argv):
        sys.exit("--export needs a file name")
    export = sys.argv[k + 1]
    del sys.argv[k:k + 2]
_, call = connect(open(sys.argv[1]).read().strip())
n = int(sys.argv[2]) if len(sys.argv) > 2 else 4
CLEAR = 0.3
all_belts, all_tiles = {}, {}  # dicts as ordered sets: neighbouring lines see the same pieces
for line in json.load(open("patterns/lines.json"))[-n:]:
    xs = [p["x"] for p in line["pieces"]]; ys = [p["y"] for p in line["pieces"]]
    cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    r = max(max(xs) - min(xs), max(ys) - min(ys)) / 2 + 20
    tiles = call("lightweight_list", x=cx, y=cy, radius_m=r).get("items", [])
    all_tiles.update(dict.fromkeys((t["x"], t["y"], t["z"]) for t in tiles))
    ms = call("get_machine_status", near_x=cx, near_y=cy, near_z=line["node"]["z"], radius_m=r, limit=100)["machines"]
    seen = set()
    for m in ms:
        for c in m.get("connections", []):
            if c["dir"] != "out" or not c.get("peer"):
                continue
            pe = c["peer"]
            pm = min(ms, key=lambda q: math.dist((q["x"], q["y"], q["z"]), (pe["x"], pe["y"], pe["z"])))
            ins = [d for d in pm.get("connections", []) if d["dir"] == "in"]
            if not ins:
                continue
            i = min(ins, key=lambda d: math.dist((d["cx"], d["cy"]), (c["cx"], c["cy"])))
            a, b = (c["cx"], c["cy"], c["cz"]), (i["cx"], i["cy"], i["cz"])
            if (a, b) in seen:
                continue
            seen.add((a, b))
            all_belts[(a, b)] = None
            hits = set()
            for k in range(41):
                t = k / 40
                x, y = a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t
                z = a[2] + (b[2] - a[2]) * (3 * t * t - 2 * t ** 3)
                for tl in tiles:
                    if abs(tl["x"] - x) < 3.9 and abs(tl["y"] - y) < 3.9 and tl["z"] + 0.5 - 1.0 < z < tl["z"] + 0.5 + CLEAR:
                        hits.add((tl["x"], tl["y"], tl["z"]))
            if hits:
                print(json.dumps({"line": line["product"], "from": m["class"][6:-2], "to": pm["class"][6:-2],
                                  "a": [round(v, 2) for v in a], "b": [round(v, 2) for v in b], "tiles": sorted(hits)}))
if export:
    def point(p):
        return {"x": float(p[0]), "y": float(p[1]), "z": float(p[2])}
    with open(export, "w", encoding="utf-8") as f:
        json.dump({"belts": [{"a": point(a), "b": point(b)} for a, b in all_belts],
                   "tiles": [point(t) for t in all_tiles]}, f)
