"""Early game help: hand mining, hand crafting and portable miners, near the player and at the player's pace."""
import json

from sfagent.fakegame.world import FakeWorld
from sfagent.mcp_client import InProcessTransport, McpServer, ToolRouter


def setup():
    clock = {"t": 0.0}
    w = FakeWorld(clock=lambda: clock["t"])
    w.fair_play = True
    w.player = (100.0, 0.0, 10.0)  # near the Normal iron node; a second iron node close by
    w.nodes.append({"resource": "Iron Ore", "purity": "Impure", "x": 150.0, "y": 20.0, "z": 10.0, "occupied": False})
    router = ToolRouter([McpServer("game", InProcessTransport(w)).connect()])
    return w, lambda tool, **a: json.loads(router.call(tool, a).text)


def test_hand_mining_takes_time_and_one_job_at_a_time():
    w, call = setup()
    ore = w.inventory.get("Iron Ore", 0)
    r = call("hands", action="mine", resource="iron", count=10)
    assert r["hands"]["running"] and r["hands"]["secondsLeft"] == 10
    assert "busy" in call("hands", action="craft", item="Iron Rod")["error"]
    w.advance(5)
    assert call("hands")["hands"]["done"] == 5
    w.advance(10)
    h = call("hands")["hands"]
    assert not h["running"] and h["done"] == 10 and w.inventory["Iron Ore"] == ore + h["gained"] > ore


def test_hand_crafting_uses_ingredients_and_stops_when_they_run_out():
    w, call = setup()
    w.inventory["Iron Ingot"] = 7
    plates = w.inventory["Iron Plate"]
    call("hands", action="craft", item="iron plate", count=5)
    w.advance(60)
    h = call("hands")["hands"]
    assert h["done"] == 2 and h["stopped"] == "ran out of ingredients"
    assert w.inventory["Iron Ingot"] == 1 and w.inventory["Iron Plate"] == plates + 4


def test_far_nodes_and_missing_bench_are_refused():
    w, call = setup()
    w.player = (5000.0, 5000.0, 10.0)
    assert "within 100 m" in call("hands", action="mine")["error"]
    assert "within 100 m" in call("portable_miner", mode="place")["error"]
    w.player = (100.0, 0.0, 10.0)
    w.has_bench = False
    assert "Crafting Bench" in call("hands", action="craft", item="Iron Rod")["error"]


def test_portable_miner_uses_one_from_inventory_and_collects_into_it():
    w, call = setup()
    have = w.inventory["Portable Miner"]
    r = call("portable_miner", mode="place", resource="iron")
    assert r["placed"] == "Iron Ore" and w.inventory["Portable Miner"] == have - 1
    again = call("portable_miner", mode="place", resource="iron")
    assert (again["x"], again["y"]) != (r["x"], r["y"])  # one per node
    w.advance(60)
    ore = w.inventory.get("Iron Ore", 0)
    got = call("portable_miner", mode="collect")["collected"]["Iron Ore"]
    assert got > 0 and w.inventory["Iron Ore"] == ore + got
    w.inventory["Portable Miner"] = 0
    assert call("portable_miner", mode="place")["missing"][0]["item"] == "Portable Miner"
