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
