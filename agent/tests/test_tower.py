"""Vertical bases (Steve, Dec 29): the floor plan of a tower."""
from sfagent import tower


def test_one_floor_per_stage_and_machines_sit_mid_tile():
    floors = tower.plan_floors(["Copper Ingot", "Wire", "Cable"], [1, 2, 1], ["Smelter", "Constructor", "Constructor"],
                               {"Wire": True, "Cable": True})
    assert [f["product"] for f in floors] == ["Copper Ingot", "Wire", "Cable"]
    for f in floors:
        assert f["uM"] % tower.CELL != 0  # on a seam the aim fell through to the floor below
        assert all(v % tower.CELL != 0 for v in f["vs"])
        assert min(f["vs"]) > tower.HALL  # the hallway stays clear
    assert floors[1]["uO"] == floors[1]["uG"]  # the merger row runs straight into the box
    assert floors[-1]["last"]
    assert tower.deck_size(floors) == (5, 4)


def test_rebuild_orders_parse():
    said = ("rusty rebuild these bases so that they build vertical and have smelters on the first floor leave room "
            "for a logistics hallway on each level")
    assert tower.REBUILD_RE.search(said)
    assert not tower.REBUILD_RE.search("belt screws to the rotor")
    assert not tower.REBUILD_RE.search("build a wire line")


def test_smelter_rows_stay_off_the_seams():
    floors = tower.plan_floors(["Iron Ingot"], [3], ["Smelter"], {})
    assert all(v % tower.CELL != 0 for v in floors[0]["vs"])


def test_efficient_order_parses():
    from sfagent.crew import EFFICIENT_RE
    assert EFFICIENT_RE.search("rusty rebuild the factories with the pure iron nodes to be more efficient")
    assert not EFFICIENT_RE.search("rusty rebuild this line")


def test_a_full_inventory_puts_refunds_in_containers_and_retries():
    # Steve, Dec 30: dismantle everything, put it in containers, rebuild from those (no forced, dropped refunds).
    calls = []
    state = {"full": True}

    def call(tool, **kw):
        calls.append((tool, kw))
        if tool == "dismantle":
            assert not kw.get("force")
            return {"error": "the player's inventory has no room for the refund (9 items), so nothing was dismantled"} \
                if state["full"] else {"dismantled": "Build_SmelterMk1_C"}
        return {}

    import sfagent.storage as storage
    real = storage.put_away
    storage.put_away = lambda c, keep=None, at=None: state.update(full=False) or {"report": "ok"}
    try:
        s = tower.Salvage(call, {"x": 0.0, "y": 0.0, "z": 0.0})
        assert s("dismantle", x=1, y=2, z=3, name="SmelterMk1").get("dismantled")
        assert len(s.boxes) == 1 and [t for t, _ in calls].count("dismantle") == 2
    finally:
        storage.put_away = real


def test_versatile_framework_order_parses():
    from sfagent.crew import FACTORY_RE
    assert FACTORY_RE.search("rusty let's rebuild everything to supply 1000 versatile framework")
    assert not FACTORY_RE.search("rusty rebuild this line")


def test_vf_aw_tower_floors():
    from sfagent import factory
    spec = factory.steel_spec(factory.VF_AW)
    assert [f["groups"][0]["product"] for f in spec] == ["Steel Ingot"] * 3 + ["Steel Beam", "Versatile Framework",
                                                                                 "Stator", "Automated Wiring"]
