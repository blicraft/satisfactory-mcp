"""Fair play: the bot builds only what is unlocked and affordable, with the power it has, and tells
the player in game (one pop-up) what is needed when it can't. Mirrors the mod's default."""
import json

from sfagent.fakegame.world import FakeWorld
from sfagent.macros import build_production_line
from sfagent.mcp_client import InProcessTransport, McpServer, ToolRouter


def setup():
    clock = {"t": 0.0}
    w = FakeWorld(clock=lambda: clock["t"])
    w.fair_play = True
    router = ToolRouter([McpServer("game", InProcessTransport(w)).connect()])
    return w, lambda tool, **a: json.loads(router.call(tool, a).text)


def machines(w):
    return [t for t in w.things if t.kind.cls != "Build_GeneratorCoal_C"]


def test_cheat_tools_are_off():
    w, call = setup()
    for tool, args in (("give_item", {"item": "Iron Plate", "count": 5}), ("teleport_player", {"x": 0, "y": 0, "z": 0})):
        assert "off in fair play" in call(tool, **args)["error"]


def test_affordable_line_builds_and_pays():
    w, call = setup()
    rods = w.inventory["Iron Rod"]
    r = build_production_line(call, w.advance, {"product": "iron ingot"})
    assert r["machinesProducing"] == r["machines"] == 2 and r["problems"] == [], r
    assert w.inventory["Iron Rod"] < rods and w.notices == []


def test_locked_belt_blocks_the_line_and_says_what_unlocks_it():
    w, call = setup()
    w.locked["Conveyor Belt Mk.1"] = "HUB upgrade 'HUB Upgrade 1'"
    r = build_production_line(call, w.advance, {"product": "iron ingot"})
    assert r["error"].startswith("blocked") and machines(w) == []  # nothing placed
    assert r["needs"]["locked"] == [{"what": "Conveyor Belt Mk.1", "unlockedBy": "HUB upgrade 'HUB Upgrade 1'"}]
    assert len(w.notices) == 1 and "Unlock Conveyor Belt Mk.1 (HUB upgrade 'HUB Upgrade 1')" in w.notices[0]["message"]
    assert "Unlock Conveyor Belt Mk.1" in w.chat[-1]["text"]  # also a chat line


def test_short_on_materials_lists_the_whole_line():
    w, call = setup()
    w.inventory["Iron Rod"] = 3
    r = build_production_line(call, w.advance, {"product": "iron ingot"})
    short = {m["item"]: m for m in r["needs"]["missing"]}
    # Two smelters (5 rods each) plus storage (10) plus merger (2): 22 rods for the whole line.
    assert short["Iron Rod"] == {"item": "Iron Rod", "need": 22, "have": 3}
    assert "19 more Iron Rod (have 3, need 22)" in w.notices[0]["message"] and machines(w) == []


def test_no_running_generator_means_power_is_needed_unless_no_power_is_on():
    w, call = setup()
    w.generator_fueled = set()
    r = build_production_line(call, w.advance, {"product": "iron ingot"})
    assert r["needs"]["power"]["spareMW"] == 0 and "MW more power" in w.notices[0]["message"]
    w2, call2 = setup()
    w2.generator_fueled = set()
    w2.no_power = True
    r2 = build_production_line(call2, w2.advance, {"product": "iron ingot"})
    assert "needs" not in r2 and r2["machinesProducing"] == 2, r2


def test_power_lines_and_poles_are_paid_for():
    w, call = setup()
    cable = w.inventory["Cable"]
    r = build_production_line(call, w.advance, {"product": "iron ingot"})
    assert r["problems"] == [] and w.inventory["Cable"] < cable  # wires cost Cable in fair play
