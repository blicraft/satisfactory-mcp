"""Re-route the Reinforced Iron Plate tower at (-1572, -468) without crossings (Dec 31, Steve said yes), floor by floor.
Every piece taken down is remembered with what it takes to put it back; undo() puts a floor back as it was."""
import math
import sys
import time

sys.path[:0] = ["scripts", "."]
from game_check import connect
from sfagent import supply

B2, L2, YL = "Conveyor Belt Mk.2", "Conveyor Lift Mk.2", -470.5
NOISE = ("Char_", "NodeMesh", "Foliage", "PowerLine")


class Job:
    def __init__(self, token):
        _, raw = connect(open(token, encoding="utf-8").read().strip())
        self.raw, self.gone, self.new = raw, [], []
        self.call = lambda t, **a: supply.stocked(raw, t, a, raw(t, **a))

    def down(self, kind, x, y, z, **back):
        """kind: Belt, Lift, Merger, Splitter, Pole. back: what restore needs (belt: end; lift: top)."""
        r = self.raw("dismantle", x=x, y=y, z=z, radius_m=0.6, name={"Belt": "ConveyorBelt", "Lift": "ConveyorLift", "Pole": "ConveyorPole"}.get(kind, kind))
        ok = bool(r.get("dismantled"))
        print("  down", kind, (x, y, z), "ok" if ok else r)
        if ok:
            self.gone.append((kind, (x, y, z), back))
        return ok

    def belt(self, a, b, keep=True, mode=None, clip=False, dry=False):
        k = dict(query=B2, from_x=a[0], from_y=a[1], from_z=a[2], to_x=b[0], to_y=b[1], to_z=b[2], radius_m=1.0)
        if mode:
            k["mode"] = mode
        if clip:
            k["allow_clip"] = True
        if dry:
            k["dry_run"] = True
        r = self.call("build_belt", **k)
        ok = "built" in r or bool(dry and r.get("valid"))
        print("  belt", a, "->", b, "ok" if ok else r, "FREE END" if r.get("freeEnd") else "", "" if r.get("joinedStart") is None else r["joinedStart"])
        if ok and keep and not dry:
            self.new.append(("Belt", a))
        return r if ok else None

    def lift(self, x, z, top, turn=180, keep=True):
        r = self.call("build", query=L2, x=x, y=-467.5, z=z, top_z=top, top_turn=turn)
        ok = "built" in r
        print("  lift", x, z, "->", top, "turn", turn, (r.get("at"), r.get("liftBaseZ"), r.get("liftHeight")) if ok else r)
        if ok and keep:
            self.new.append(("Lift", (r["at"]["x"], r["at"]["y"], z)))
        return r if ok else None

    def attach(self, what, x, y, z, yaw):
        r = self.call("build", query="Conveyor " + what, x=x, y=y, z=z - 1.0, yaw=yaw, at_z=True, snap=False)
        ok = "built" in r
        at = r.get("at") or {}
        print("  put", what, (x, y, z), yaw, at if ok else r)
        if ok:
            self.new.append((what, (at.get("x", x), at.get("y", y), at.get("z", z))))
        return r if ok else None

    def ports(self, x, y, z, r=1.5):
        ms = self.raw("get_machine_status", near_x=x, near_y=y, near_z=z, radius_m=r, limit=5).get("machines", [])
        m = min(ms, key=lambda m: math.dist((m["x"], m["y"], m["z"]), (x, y, z)), default=None)
        return m and (m["class"], [(c["dir"], round(c["cx"], 1), round(c["cy"], 1), round(c["cz"], 1), bool(c.get("connected"))) for c in m["connections"]])

    def clips(self, z0=0, z1=99):
        out = []
        for i in self.raw("find_clipping", x=-1552, y=-450, radius_m=45, limit=300)["items"]:
            h = [(round(q["atM"], 1), q["with"]) for q in i["hits"] if not any(n in q["with"] for n in NOISE)]
            if h and z0 < i["z"] < z1:
                out.append(((i["x"], i["y"], i["z"]), i["lengthM"], h))
        return out

    def undo(self):
        """New pieces off, old ones back: mergers, then lifts, then belts."""
        for kind, p in reversed(self.new):
            r = self.raw("dismantle", x=p[0], y=p[1], z=p[2], radius_m=0.8, name={"Belt": "ConveyorBelt", "Lift": "ConveyorLift"}.get(kind, kind))
            print("  undo", kind, p, bool(r.get("dismantled")) or r)
        ok, self.new = True, []
        for want in (("Merger", "Splitter"), ("Lift",), ("Belt",)):
            for kind, p, back in self.gone:
                if kind not in want:
                    continue
                r = self.attach(kind, *p, back.get("yaw", 270)) if kind in ("Merger", "Splitter") else \
                    self.lift(p[0], p[2], back["top"], keep=False) if kind == "Lift" else self.belt(p, back["end"], keep=False, clip=True)
                ok = ok and bool(r)
        self.gone, self.new = [], []
        return ok


def links(call):
    net = call("conveyor_network")
    n = net["nodes"]
    p = lambda k: None if k < 0 else (n[k]["class"][6:-2], round(n[k]["x"], 1), round(n[k]["y"], 1), round(n[k]["z"], 1))
    return {(p(l["from"]), p(l["to"])) for l in net["links"]}
