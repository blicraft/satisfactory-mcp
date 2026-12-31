"""Building at real cost (Dec 31)."""
import json
from collections import Counter
from types import SimpleNamespace as NS

from sfagent import loop, supply


class World:
    """Two containers (the near one feeds a machine) and an empty inventory."""
    def __init__(self, **far):
        self.boxes = {(1, 0): {"Iron Plate": 500}, (90, 0): dict(far)}
        self.inv, self.log = Counter(), []

    def __call__(self, tool, **a):
        self.log.append(tool)
        if tool == "get_progress":
            return {"inventory": dict(self.inv), "gameSettings": {"noBuildCost": False, "noPower": False}, "power": {"availableMW": 570}}
        if tool == "list_storages":
            return {"storages": [{"x": x, "y": y, "z": 0, "items": [{"item": i, "count": n} for i, n in b.items()]}
                                 for (x, y), b in self.boxes.items()]}
        if tool == "get_machine_status":
            at = (a["near_x"], a["near_y"])
            return {"machines": [{"class": "Storage", "x": at[0], "y": at[1], "z": 0,
                                  "connections": [{"dir": "out", "connected": at == (1, 0)}]}]}
        if tool == "stash":
            t, b = a["take"][0], self.boxes[(a["near_x"], a["near_y"])]
            k = min(t["count"], b.get(t["item"], 0))
            b[t["item"]] -= k
            self.inv[t["item"]] += k
            return {"taken": {t["item"]: k}}
        if tool == "list_recipes":
            return {"items": [{"hologram": "h", "products": [{"item": a["item"]}], "ingredients": [{"item": "Iron Plate", "count": 1}]}]}
        if tool == "build_many":
            rs = [self("build", **i) for i in a["items"]]
            return {"built": sum("built" in r for r in rs), "results": rs}
        if self.inv["Iron Plate"] < 1:
            return {"error": "not enough materials", "missing": [{"item": "Iron Plate", "need": 1, "have": 0}]}
        self.inv["Iron Plate"] -= 1
        return {"built": "X"}


def test_a_refused_build_fetches_parts_and_never_from_a_feeding_box():
    w = World(**{"Iron Plate": 60})
    agent = NS(router=NS(specs=[], call=lambda n, a: NS(text=json.dumps(w(n, **a)))), _bot_field=lambda s: None)
    agent._raw_json = lambda t, **a: loop.Agent._raw_json(agent, t, **a)
    r = loop.Agent._call_game(agent, "build", {"query": "Conveyor Belt Mk.1", "x": 0, "y": 0})
    assert json.loads(r.text) == {"built": "X"} and w.boxes[(1, 0)]["Iron Plate"] == 500 and w.boxes[(90, 0)]["Iron Plate"] == 10
    w = World()
    assert "error" in supply.stocked(w, "build", {"query": "q"}, w("build"))


def test_a_batch_is_finished_with_fetched_parts():
    w = World(**{"Iron Plate": 60})
    items = [{"query": "Foundation (1 m)", "x": 0, "y": 0}] * 3
    r = supply.stocked(w, "build_many", {"items": items}, w("build_many", items=items))
    assert r["built"] == 3 and all("built" in x for x in r["results"])


def test_the_milestone_frames_are_never_used():
    w = World(**{"Modular Frame": 910})
    assert supply.fetch(w, {"Modular Frame": 50}, (0, 0)) == {"Modular Frame": 10}
    assert supply.missing(w, Counter(), {"Modular Frame": 30, "Iron Plate": 5}) == {"Modular Frame": 20, "Iron Plate": 5}  # 10 are in the inventory


def test_a_job_that_would_trip_the_grid_isnt_started(monkeypatch):
    monkeypatch.setattr(supply, "full_load", lambda c: 499.0)
    w = World()
    assert supply.check(w, Counter(), 32) is None
    assert "more generators" in supply.check(w, Counter(), 71)
