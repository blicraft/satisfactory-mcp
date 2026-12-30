"""Re-belt splitter/merger side belts that cross (Dec 30). Usage: fix_crossed.py TOKENFILE [dry]"""
import json, math, sys
sys.path.insert(0, "scripts")
from game_check import connect
from sfagent.macros import side_ports, _belt
_, call = connect(open(sys.argv[1]).read().strip())
dry = len(sys.argv) > 2
L = json.load(open("patterns/lines.json"))[-4:]
fixed = 0
for line in L:
    for p in line["pieces"]:
        if "Attachment" not in p["cls"]:
            continue
        ms = call("get_machine_status", near_x=p["x"], near_y=p["y"], near_z=p["z"], radius_m=1.0, limit=3)["machines"]
        att = next((m for m in ms if "Attachment" in m["class"]), None)
        if not att:
            continue
        merger = "Merger" in att["class"]
        d = "in" if merger else "out"
        # the machine end of each side belt: its peer's port facing back
        pairs = []
        for cn in att["connections"]:
            if cn["dir"] != d or not cn.get("connected") or "peer" not in cn:
                continue
            peer = cn["peer"]
            pm = min(call("get_machine_status", near_x=peer["x"], near_y=peer["y"], near_z=peer["z"], radius_m=2, limit=3)["machines"],
                     key=lambda m: math.dist((m["x"], m["y"]), (peer["x"], peer["y"])))
            port = min((c for c in pm["connections"] if c["dir"] == ("out" if merger else "in")),
                       key=lambda c: math.dist((c["cx"], c["cy"]), (cn["cx"], cn["cy"])))
            pairs.append((cn, pm, port))
        if len(pairs) < 2:
            continue
        want = side_ports(att, d, [pt for _, _, pt in pairs])
        bad = [(cn, pm, pt, w) for (cn, pm, pt), w in zip(pairs, want) if w and (w["cx"], w["cy"]) != (cn["cx"], cn["cy"])]
        print(att["class"][26:], round(att["x"]), round(att["y"]), "crossed:", len(bad))
        if dry or not bad:
            continue
        for cn, pm, pt, w in bad:  # belt starts at the machine's out (merger) or at the splitter port (splitter)
            s = pt if merger else cn
            r = call("dismantle", x=s["cx"], y=s["cy"], z=s["cz"], radius_m=0.8, name="ConveyorBelt")
            print("  down", r.get("dismantled"), r.get("error"))
        att = call("get_machine_status", near_x=att["x"], near_y=att["y"], near_z=att["z"], radius_m=1.0, limit=3)["machines"][0]
        for cn, pm, pt, w in bad:
            w2 = min((c for c in att["connections"] if c["dir"] == d), key=lambda c: math.dist((c["cx"], c["cy"]), (w["cx"], w["cy"])))
            r = _belt(call, pm, att, o=pt, i=w2) if merger else _belt(call, att, pm, o=w2, i=pt)
            print("  belt", "built" in r, r.get("error") or r.get("reasons"))
            fixed += "built" in r
print("fixed", fixed)
