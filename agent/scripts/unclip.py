"""Re-route clipping belts one at a time (Steve: "a belt should not clip with anything including other belts").

Usage (from agent/): python scripts/unclip.py TOKENFILE [max_belts]   (reads devcycle/clipping.json from a find_clipping scan)
Same ports, new path. SAFE BY DESIGN (Dec 30 lesson: 25 belts were taken down and couldn't be put back):
- before removing a belt, its exact old path is known (start, end, length) and it can be restored with build_belt
  allow_clip=true, which exists ONLY for restoring a belt as it was; a new route must be clean (no allow_clip);
- after each removal the old belt is restored first if no clean route is found, then the result is checked;
- the run STOPS at the first belt it cannot restore, and says where.
"""
import sys, json, math, time
sys.path.insert(0, "scripts")
from game_check import connect
_, call = connect(open(sys.argv[1]).read().strip())
LIMIT = int(sys.argv[2]) if len(sys.argv) > 2 else 99
SKIP_ZONES = [((-1085, -470), 4), ((-865, -1430), 120)]  # pipe box, coal power site
IGN = ("Char_", "InstancedFoliage", "BP_ResourceNode", "Build_PowerLine")

def real(i):
    L = i["lengthM"]
    return [h for h in i.get("hits", []) if not h["with"].startswith(IGN) and 2.5 < h["atM"] < L - 2.5]

def scan(x, y, r=60):
    return call("find_clipping", x=x, y=y, radius_m=r, limit=200)["items"]

def at(i, p, tol=0.3):
    return math.dist((i["x"], i["y"], i["z"]), p) < tol

def build(s, e, mode, via=None, dry=False, restore=False):
    a = dict(from_x=s[0], from_y=s[1], from_z=s[2], to_x=e[0], to_y=e[1], to_z=e[2], radius_m=0.8,
             query="Conveyor Belt Mk.2", mode=mode)
    if via: a["via"] = [dict(x=v[0], y=v[1], z=v[2]) for v in via]
    if dry: a["dry_run"] = True
    if restore: a["allow_clip"] = True
    return call("build_belt", **a)

def has_port(p):
    ms = call("get_machine_status", near_x=p[0], near_y=p[1], near_z=p[2], radius_m=4, limit=10).get("machines", [])
    return any(math.dist((c["cx"], c["cy"], c["cz"]), p) < 0.8 for m in ms for c in m.get("connections", []))

log = []
items = [i for i in json.load(open("../devcycle/clipping.json")) if real(i)]
items = [i for i in items if not any(math.dist((i["x"], i["y"]), c) < r for c, r in SKIP_ZONES)]
print(len(items), "belts with real clips")
call("save_game", name="MCP before unclip"); time.sleep(4)
done = 0
for i in items:
    if done >= LIMIT: break
    s = (i["x"], i["y"], i["z"]); e = (i["end"]["x"], i["end"]["y"], i["end"]["z"])
    now = [j for j in scan(s[0], s[1], 5) if at(j, s)]
    if not now or not real(now[0]):
        log.append((s, "already clean")); continue
    before = len(real(now[0]))
    if not (has_port(s) and has_port(e)):
        log.append((s, "skipped: an end is on a pole or lift (no restore path proven)")); continue
    d = call("dismantle", x=s[0], y=s[1], z=s[2], radius_m=0.4, name="Belt")
    if not d.get("dismantled"):
        log.append((s, f"dismantle failed {d}")); continue
    mx, my, mz = [(a + b) / 2 for a, b in zip(s, e)]
    ux, uy = e[0] - s[0], e[1] - s[1]; n = math.hypot(ux, uy) or 1; px, py = -uy / n, ux / n
    tries = [("curve", None), ("straight", None)] + [("curve", [(mx + k * px, my + k * py, mz + dz)])
             for k, dz in ((2, 0), (-2, 0), (0, 1.5), (4, 0), (-4, 0), (3, 1.5), (-3, 1.5))]
    best = None
    for mode, via in tries:
        dr = build(s, e, mode, via, dry=True)
        if not dr.get("valid"): continue
        r = build(s, e, mode, via)
        if not r.get("built"): continue
        time.sleep(0.5)
        mine = [j for j in scan(s[0], s[1], 5) if at(j, s)]
        n_hits = len(real(mine[0])) if mine else 0
        if n_hits == 0:
            best = (mode, via, 0); break
        if best is None or n_hits < best[2]: best = (mode, via, n_hits)
        call("dismantle", x=s[0], y=s[1], z=s[2], radius_m=0.4, name="Belt")
    if best and best[2] == 0:
        log.append((s, f"clean via {best[0]} {best[1]}")); done += 1; continue
    # nothing clean: put the old belt back as it was (the game's own routing between the same two ports)
    r = build(s, e, "curve", restore=True)
    if not r.get("built"):
        r = build(s, e, "straight", restore=True)
    if not r.get("built"):
        log.append((s, f"STOPPED: could not restore: {r.get('reasons') or r.get('error')}"))
        print(*log, sep="\n"); sys.exit(1)
    back = [j for j in scan(s[0], s[1], 5) if at(j, s)]
    if not back or abs(back[0]["lengthM"] - i["lengthM"]) > 2.0:
        log.append((s, f"STOPPED: restored belt differs (length {back[0]['lengthM'] if back else None} vs {i['lengthM']})"))
        print(*log, sep="\n"); sys.exit(1)
    log.append((s, f"no clean route; restored as before ({before} clip(s) left, for Steve)"))
    done += 1
for l in log: print(l)
json.dump(log, open("../devcycle/unclip_log.json", "w"))
