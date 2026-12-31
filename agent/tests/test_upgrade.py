"""Belts, lifts and Miners upgraded in place (Dec 31)."""
from sfagent import upgrade


def test_orders():
    assert upgrade.parse("start upgrading belts to meet higher production demand") == {"what": "belts", "tier": None, "all": False, "fit": True, "at": None}
    assert upgrade.parse("upgrade all the belts to mk 3") == {"what": "belts", "tier": 3, "all": True, "fit": False, "at": None}
    assert upgrade.parse("upgrade the miners at -996, -1468")["at"] == [-996.0, -1468.0]
    assert upgrade.parse("build a belt here") is None


def world(answers, belts=3):
    log = []
    def call(n, **a):
        log.append((n, a))
        if n == "get_progress":
            return {"unlockedBuildings": ["Conveyor Belt Mk.1", "Conveyor Belt Mk.2", "Conveyor Lift Mk.1"]}
        if n == "find_buildables":
            its = [{"class": "Build_ConveyorBeltMk1_C", "x": 10 * k, "y": 0, "z": 0} for k in range(belts)] if a["name"] == "ConveyorBelt" else []
            its += [{"class": "Build_ConveyorBeltMk2_C", "x": 1, "y": 1, "z": 0}] if its else []
            return {"totalMatches": len(its), "items": its}
        return answers.pop(0) if n == "upgrade" else {}
    return call, log


OK = {"built": "x", "connectionsBefore": 2, "connectionsAfter": 2}


def test_only_the_slower_ones_and_a_save_first():
    call, log = world([dict(OK) for _ in range(3)])
    r = upgrade.run(call, at=[0, 0])
    ups = [a for n, a in log if n == "upgrade"]
    assert r["done"] == 3 and {a["query"] for a in ups} == {"Conveyor Belt Mk.2"} and not r["problems"]
    names = [n for n, _ in log]
    assert names.index("save_game") < names.index("upgrade")


def test_stops_when_a_connection_is_lost_or_parts_run_out():
    call, log = world([dict(OK, connectionsAfter=1), dict(OK), dict(OK)])
    r = upgrade.run(call, at=[0, 0])
    assert r["done"] == 1 and "connection was lost" in r["report"]
    call, _ = world([dict(OK), {"error": "not enough materials", "missing": [{"item": "Reinforced Iron Plate"}]}])
    assert "ran out of Reinforced Iron Plate" in upgrade.run(call, at=[0, 0])["report"]


def test_a_mark_not_unlocked_is_said():
    call, _ = world([dict(OK) for _ in range(3)])
    assert "Conveyor Belt Mk.3 isn't unlocked" in upgrade.run(call, tier=3, at=[0, 0])["report"]


def test_the_efficient_order():
    got = upgrade.parse("upgrade all belts to their most efficient speed")
    assert got["fit"] and got["all"] and got["tier"] is None


def N(cls, makes=None, takes=None, **k):
    return {"class": cls, "makes": makes or {}, "takes": takes or {}, "x": 0, "y": 0, "z": 0, **k}


def L(a, b):
    return {"from": a, "to": b, "pieces": [{"class": "Build_ConveyorBeltMk1_C", "x": a, "y": b, "z": 0}]}


SMELT = dict(makes={"Iron Ingot": 30}, takes={"ore": 30}, clock=1.0)


def line(ore, smelters, **last):
    nodes = [N("Build_MinerMk1_C", {"ore": ore}), N("Build_ConveyorAttachmentSplitter_C")]
    nodes += [N("Build_SmelterMk1_C", **SMELT) for _ in range(smelters)]
    if last:
        nodes[-1].update(last)
    links = [L(0, 1)] + [L(1, 2 + k) for k in range(smelters)]
    m, box = len(nodes), len(nodes) + 1
    nodes += [N("Build_ConveyorAttachmentMerger_C"), N("Build_StorageContainerMk1_C", storage=True)]
    return nodes, links + [L(2 + k, m) for k in range(smelters)] + [L(m, box)]


def test_flows():
    assert upgrade.flows(*line(120, 3), 1200) == [90, 30, 30, 30, 30, 30, 30, 90]   # the smelters can't take more
    assert upgrade.flows(*line(60, 3), 1200) == [60, 20, 20, 20, 20, 20, 20, 60]    # the Miner gives no more
    assert upgrade.flows(*line(120, 3, paused=True), 1200)[0] == 60                 # a paused smelter takes nothing


def test_only_the_belts_that_need_it():
    nodes, links = line(120, 3)
    log = []
    def call(n, **a):
        log.append((n, a))
        return {"conveyor_network": {"nodes": nodes, "links": links},
                "get_progress": {"unlockedBuildings": ["Conveyor Belt Mk.1", "Conveyor Belt Mk.2", "Conveyor Belt Mk.3"]},
                "upgrade": dict(OK)}.get(n, {})
    r = upgrade.run(call, everywhere=True, at=[0, 0], fitted=True)
    ups = [a for n, a in log if n == "upgrade"]
    assert r["done"] == 2 and {a["query"] for a in ups} == {"Conveyor Belt Mk.2"} and "8 belt runs: 2 too slow" in r["report"]


def test_lifts_wait_for_the_mod_that_keeps_their_top():
    def go(ready):
        log = []
        def call(n, **a):
            log.append((n, a))
            if n == "get_progress":
                return {"unlockedBuildings": ["Conveyor Lift Mk.2"]}
            if n == "find_buildables":
                return {"totalMatches": 1, "items": [{"class": "Build_ConveyorLiftMk1_C", "x": 0, "y": 0, "z": 0}] if a["name"] == "ConveyorLift" else []}
            if n == "upgrade":
                return {"valid": True, "dryRun": True, **({"endsReady": True} if ready else {})} if a.get("dry_run") else dict(OK)
            return {}
        return upgrade.run(call, at=[0, 0]), [a for n, a in log if n == "upgrade" and not a.get("dry_run")]
    r, real = go(False)
    assert not real and "newest mod" in r["report"]
    r, real = go(True)
    assert len(real) == 1 and r["done"] == 1
