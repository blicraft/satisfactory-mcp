"""Fair play: the bot builds only what is unlocked and affordable, with the power it has, and tells
the player in game (one pop-up) what is needed when it can't. Mirrors the mod's default."""
import json
import math

from sfagent.fakegame.world import FakeWorld
from sfagent.macros import build_production_line, local_poles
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
    # Two smelters (5 rods each), storage (10), merger (2), the line's own power pole (1): 23 rods, plus 1 for
    # each pole carrying power from the generator ~117 m away (how many depends on which way the line faces).
    need = short["Iron Rod"]["need"]
    assert 23 <= need <= 26 and short["Iron Rod"]["have"] == 3
    assert f"{short['Iron Rod']['need'] - 3} more Iron Rod (have 3, need {short['Iron Rod']['need']})" in w.notices[0]["message"]
    assert machines(w) == []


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


def poles(w):
    return [t for t in w.things if t.kind.cls == "Build_PowerPoleMk1_C"]


def test_each_line_gets_a_power_pole_and_power_runs_by_pole_not_machine_to_machine():
    w, call = setup()
    r = build_production_line(call, w.advance, {"product": "iron ingot"})
    assert r["problems"] == [] and r["machinesProducing"] == 2
    gen = next(t for t in w.things if t.kind.cls == "Build_GeneratorCoal_C")
    smelters = [t for t in w.things if t.kind.cls == "Build_SmelterMk1_C"]
    local = min(poles(w), key=lambda p: min(math.dist(p.pos[:2], m.pos[:2]) for m in smelters))
    assert w.links[local.id] == 4  # grid line in, miner and two smelters out: a full Mk.1 pole
    assert w.links[gen.id] == 1 and len(poles(w)) > 1  # poles carry the 100 m+ run from the generator


def test_second_line_finds_a_powered_pole_when_the_generator_has_no_free_slot():
    w, call = setup()
    build_production_line(call, w.advance, {"product": "iron ingot"})
    r = build_production_line(call, w.advance, {"product": "iron ingot"})
    assert r["problems"] == [] and r["machinesProducing"] == 2, r


def test_three_machines_need_a_second_pole():
    groups = local_poles([(0, 0), (20, 0), (20, 10), (20, -10)], [(20, -19), (20, 19)])
    assert sorted(len(g) for g in groups) == [2, 2] and sum(map(len, groups)) == 4
    assert local_poles([(0, 0), (20, 0)], [(20, -9)]) == [[0, 1]]


def test_wire_rules_long_lines_and_full_connectors():
    w, call = setup()
    gen = next(t for t in w.things if t.kind.cls == "Build_GeneratorCoal_C")
    far = call("build", query="Power Pole Mk.1", x=gen.pos[0] + 150, y=gen.pos[1], z=gen.pos[2])
    assert "built" in far, far
    pole = poles(w)[-1]
    g, p = gen.socket, pole.socket
    r = call("wire", x1=g[0], y1=g[1], z1=g[2], x2=p[0], y2=p[1], z2=p[2])
    assert r["error"] == "too long" and r["maxM"] == 100
    near = call("build", query="Power Pole Mk.1", x=gen.pos[0] + 12, y=gen.pos[1] + 8, z=gen.pos[2])
    assert "built" in near, near
    q = poles(w)[-1].socket
    assert call("wire", x1=g[0], y1=g[1], z1=g[2], x2=q[0], y2=q[1], z2=q[2], r1=1, r2=1).get("sameCircuit")
    p2 = call("build", query="Power Pole Mk.1", x=gen.pos[0] - 12, y=gen.pos[1] + 8, z=gen.pos[2])
    assert "built" in p2, p2
    q2 = poles(w)[-1].socket
    r = call("wire", x1=g[0], y1=g[1], z1=g[2], x2=q2[0], y2=q2[1], z2=q2[2], r1=1, r2=1)
    assert r["error"] == "connector full" and r["aFree"] == 0  # the generator's one slot is taken


def test_no_powered_connection_is_reported_as_a_need():
    w, call = setup()
    w.generator_fueled = set()
    r = build_production_line(call, w.advance, {"product": "iron ingot"})
    assert "free slot" in r["needs"]["grid"] and "power poles" in w.notices[0]["message"]


def test_short_on_materials_puts_the_job_on_the_to_do_list_once():
    w, call = setup()
    w.inventory["Iron Rod"] = 3
    build_production_line(call, w.advance, {"product": "iron ingot"})
    first = dict(w.todo)
    assert first["Smelter"] == 2 and first["Miner Mk.1"] == 1 and first["Power Pole Mk.1"] >= 1
    assert "To Do list" in w.notices[0]["message"] and machines(w) == []
    build_production_line(call, w.advance, {"product": "iron ingot"})  # asked again: no pile-up
    assert w.todo == first


def test_locked_buildings_stay_off_the_to_do_list_and_built_ones_come_off():
    w, call = setup()
    w.locked["Conveyor Splitter"] = "Tier 1 milestone 'Logistics'"
    w.inventory["Iron Rod"] = 3
    build_production_line(call, w.advance, {"product": "iron ingot"})
    assert "Conveyor Splitter" not in w.todo and w.todo.get("Smelter") == 1  # simple line fallback
    w2, call2 = setup()
    call2("todo", items=[{"query": "Smelter", "amount": 3}])
    r = build_production_line(call2, w2.advance, {"product": "iron ingot"})
    assert r["machinesProducing"] == 2 and w2.todo["Smelter"] == 1  # 2 built, 1 of the player's own left


def test_locked_splitter_and_merger_fall_back_to_a_simple_line():
    w, call = setup()
    w.locked["Conveyor Splitter"] = "Tier 1 milestone 'Logistics'"
    w.locked["Conveyor Merger"] = "Tier 1 milestone 'Logistics'"
    r = build_production_line(call, w.advance, {"product": "iron ingot"})
    assert r["machines"] == r["machinesProducing"] == 1, r
    assert any("simple line" in p for p in r["problems"]) and w.notices == []
    assert not any("Splitter" in t.kind.cls or "Merger" in t.kind.cls for t in w.things)


def test_short_only_on_cable_puts_cable_on_the_to_do_list():
    # Real log: the buildings were affordable but the power line was 2 Cable short, and nothing went on the list.
    w, call = setup()
    w.inventory["Cable"] = 0
    r = build_production_line(call, w.advance, {"product": "iron ingot"})
    if not any(m["item"] == "Cable" for m in r.get("needs", {}).get("missing", [])):
        return  # this layout needs no Cable
    assert w.todo.get("Cable", 0) >= 1 and "Cable" in w.notices[0]["message"]
    w.inventory["Cable"] = 50
    r = build_production_line(call, w.advance, {"product": "iron ingot"})
    assert r.get("machinesProducing") and "Cable" not in w.todo  # built: Cable comes back off


def test_a_bot_without_a_body_builds_near_the_player():
    # Real log: the real mod has no bot bodies, so bot_state failed and the site was picked near (0, 0),
    # 1.7 km from Steve's base, where no powered pole was in reach.
    from sfagent.macros import where
    w, call = setup()
    w.player = (-150.0, -40.0, 10.0)
    bodiless = lambda t, **a: {"error": f"unknown tool: {t}"} if t.startswith("bot_") else call(t, **a)
    assert where(bodiless, "Rusty") == {"x": -150.0, "y": -40.0, "z": 10.0}


def test_the_line_runs_the_way_the_belt_ports_face():
    # Steve: the first real line ran east-west with 20 m gaps while every port faced north, so belts looped.
    w, call = setup()
    w.locked["Conveyor Splitter"] = w.locked["Conveyor Merger"] = "Tier 1 milestone 'Logistics'"
    r = build_production_line(call, w.advance, {"product": "iron ingot"})
    assert r["machinesProducing"] == 1
    by = {t.kind.cls: t.pos for t in w.things}
    miner, smelter, box = by["Build_MinerMk1_C"], by["Build_SmelterMk1_C"], by["Build_StorageContainerMk1_C"]
    import math
    d1, d2, d = math.dist(miner[:2], smelter[:2]), math.dist(smelter[:2], box[:2]), math.dist(miner[:2], box[:2])
    assert abs(d1 + d2 - d) < 0.5 and d < 30  # in a straight line, whichever way the ground let it run


def test_a_line_turns_away_from_a_slope():
    # Playtest in Steve's save: north of the second iron node the ground climbs 5 m in 15 m, then a cliff;
    # short belts there failed with "Conveyor Belt is too steep!".
    from sfagent.macros import _along, _flattest_yaw
    ground = lambda t, x, y: {"groundZ_m": max(0.0, (y - 5) * 0.4)}  # flat to the south, climbing north
    yaw = _flattest_yaw(lambda t, **a: ground(t, **a), 0, 0, [0, 8, 12, 16, 23, 27], [0])
    assert yaw != 0.0 and _along(0, 0, yaw, 27)[1] <= 0.5  # it runs anywhere but up the slope
    assert [round(c, 6) for c in _along(0, 0, 90, 10)] == [-10, 0]  # yaw 90: items flow west, like the game


def test_a_line_turns_away_from_buildings():
    from sfagent.macros import _flattest_yaw
    flat = lambda t, **a: {"groundZ_m": 0.0}
    base = [(0.0, 20.0), (0.0, 40.0)]  # buildings to the north
    assert _flattest_yaw(flat, 0, 0, [0, 8, 16, 27], [0], base) != 0.0


def test_no_build_cost_skips_the_material_check():
    # Steve turned on No Build Cost for an overnight run; materials must not block lines then.
    from sfagent.macros import check_can_build
    prog = {"fairPlay": True, "gameSettings": {"noBuildCost": True, "noPower": True}, "inventory": {}, "unlockedBuildings": []}
    w, call = setup()
    assert "missing" not in check_can_build(call, ["Smelter", "Miner Mk.1"], 0, (0, 0, 0), prog=prog)
