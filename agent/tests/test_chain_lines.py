"""Lines that chain back to the ore: screws (Steve: "figure out how best to build a screw line")."""
import json

from sfagent.fakegame.world import FakeWorld
from sfagent.macros import build_production_line, chain_for, pole_caps, stage_counts
from sfagent.mcp_client import InProcessTransport, McpServer, ToolRouter


def setup():
    w = FakeWorld(clock=lambda: 0.0)
    w.fair_play = True
    router = ToolRouter([McpServer("game", InProcessTransport(w)).connect()])
    return w, lambda t, **a: json.loads(router.call(t, a).text)


def test_screws_chain_back_to_iron_ore():
    assert chain_for("Screw") == ["Iron Ingot", "Iron Rod", "Screw"]
    assert chain_for("Cable") == ["Copper Ingot", "Wire", "Cable"]


def test_screw_line_counts_match_the_guide_video():
    # Kibitz guide book 19:09 (knowledge base): 1 smelter -> 2 rod -> 3 screw constructors, 120 screws/min.
    assert stage_counts(chain_for("Screw"), 60.0, True) == [1, 2, 3]
    assert stage_counts(chain_for("Screw"), 60.0, False) == [1, 1, 1]  # no splitters yet: 40 screws/min


def test_pole_slots_in_a_chain():
    assert pole_caps(1) == [3] and pole_caps(2) == [2, 3] and pole_caps(3) == [2, 2, 3]


def test_a_full_screw_line_makes_screws():
    w, call = setup()
    r = build_production_line(call, w.advance, {"product": "screws"})
    assert [s["machines"] for s in r["stages"]] == [1, 2, 3] and r["expectedPerMin"] == 120
    assert r["machinesProducing"] == 6 and r["problems"] == [], r
    w.advance(120)
    assert any(t.stored.get("Screw", 0) > 0 for t in w.things if t.kind.storage)


def test_without_splitters_a_simple_screw_line():
    w, call = setup()
    w.locked["Conveyor Splitter"] = w.locked["Conveyor Merger"] = "Tier 1 milestone 'Logistics'"
    r = build_production_line(call, w.advance, {"product": "screw"})
    assert [s["machines"] for s in r["stages"]] == [1, 1, 1] and r["expectedPerMin"] == 40
    assert r["machinesProducing"] == 3 and any("simple line" in p for p in r["problems"])


def test_improve_a_players_screw_line_offers_the_better_layout():
    # Real chat: "rebuild this line so that it's more efficient" about Steve's own 1 -> 1 -> 1 screw line got
    # a plan for an unrelated iron ingot line.
    from sfagent.crew import Crew
    from sfagent.lines import LineBook
    from sfagent.llm import ScriptedChat
    import tempfile
    w, call = setup()
    w.locked["Conveyor Splitter"] = w.locked["Conveyor Merger"] = "Tier 1 milestone 'Logistics'"
    r = build_production_line(call, w.advance, {"product": "screw"})  # stands in for the player's own line
    w.player = (r["storage"]["x"], r["storage"]["y"], 10.0)
    w.locked.clear()  # Logistics unlocked since
    router = ToolRouter([McpServer("game", InProcessTransport(w)).connect()])
    crew = Crew(router, {"Rusty": ScriptedChat([])}, lines=LineBook(tempfile.mkdtemp()))
    crew.ensure_bots()
    w.say("Steve", "rusty rebuild this line so that it's more efficient")
    crew.poll()
    said = [m["text"] for m in w.chat if m["sender"] == "Rusty"][-1]
    assert "about 40/min" in said and "1 Iron Ingot -> 2 Iron Rod -> 3 Screw" in said and "120" in said, said
    w.say("Steve", "rusty do it")
    crew.poll()
    [res] = crew.run_pending()
    assert res.success, [m["text"] for m in w.chat if m["sender"] == "Rusty"][-3:]


def test_a_foundation_pad_covers_the_line_and_leaves_the_miner_clear():
    # Overnight: lines on uneven ground got "too steep" belts; a flat foundation pad keeps every port level.
    import math
    from sfagent.macros import pad_cells
    line = [(0, 12), (0, 60), (-20, 12), (20, 60)]
    cells = pad_cells(line, (0, 0))
    assert all(math.dist(c, (0, 0)) > 14 for c in cells)  # the miner stands on the node
    assert all((c[0] - 4) % 8 == 0 and (c[1] - 4) % 8 == 0 for c in cells)  # world-grid cells
    assert any(abs(c[0]) <= 4 and abs(c[1] - 60) <= 4 for c in cells)  # reaches the far end


def test_gentle_directions_are_compared_by_spread():
    # The probe also hits buildings: a few bumps of 0.18/m beat a flatter 0.24/m step on 1.5 m of ground.
    from sfagent.macros import _ranked_yaws
    def ground(t, x, y):
        if y > 0:  # north: one 1 m step, otherwise flat
            return {"groundZ_m": 0.0 if y < 30 else 1.0}
        return {"groundZ_m": [0.0, 1.4, 2.8, 1.0, 3.2][int(-y) // 12 % 5]}  # south: bumpy, several metres
    yaws = _ranked_yaws(lambda t, **a: ground(t, **a), 0, 0, [8, 16, 27, 33, 45, 55], [0], [])
    assert yaws[0] in (0.0, 90.0, 270.0) and yaws.index(0.0) < yaws.index(180.0)


def test_improve_says_a_line_with_a_full_container_is_stopped_not_slow():
    # Real chat (Dec 29): both screw lines at Steve's base sat at 12000 Screws, and the advice blamed the stages.
    from sfagent.advisor import improve_plan

    def mach(cls, x, item=None, stored=None):
        return {"class": f"Build_{cls}_C", "x": x, "y": 0.0, "z": 0.0, "producing": False,
                "recipeProducts": [{"item": item}] if item else [], "storedItems": stored or {}}
    line = [mach("MinerMk1", 0), mach("SmelterMk1", 8, "Iron Ingot"), mach("ConstructorMk1", 16, "Iron Rod"),
            mach("ConstructorMk1", 24, "Screws"), mach("StorageContainerMk1", 32, stored={"Screws": 12000})]
    answers = {"get_player_state": {"positionMeters": {"x": 30, "y": 0, "z": 0}},
               "get_machine_status": {"machines": line}, "get_progress": {"unlockedBuildings": []}}
    plan = improve_plan(lambda tool, **a: answers.get(tool, {}), "Rusty")
    assert not plan.steps and "stopped, not slow" in plan.notes[0] and "12000 Screws" in plan.notes[0], plan.notes


def test_a_last_stage_that_outruns_one_belt_gets_a_container_per_machine():
    # Real game (Dec 29): 3 screw constructors make 120/min but their merged belt carries 60, so both screw lines at
    # Steve's base ran at half speed. Now each screw constructor fills its own container (40/min a belt).
    w, call = setup()
    r = build_production_line(call, w.advance, {"product": "screw"})
    assert r["machinesProducing"] == r["machines"] == 6, r
    boxes = [t for t in w.things if t.kind.storage]
    mergers = [t for t in w.things if t.kind.cls == "Build_ConveyorAttachmentMerger_C"]
    assert len(boxes) == 3 and len(mergers) == 1  # one merger left: the rod stage (30/min fits one belt)
    w.advance(120)
    assert all(b.stored.get("Screw", 0) > 0 for b in boxes)
    # Cable: 1 cable constructor, 30/min: one container as before.
    w2, call2 = setup()
    build_production_line(call2, w2.advance, {"product": "cable"})
    assert len([t for t in w2.things if t.kind.storage]) == 1


def test_expand_a_wire_line_into_a_cable_line():
    # Real chat (Dec 29): "rusty expand this wire line into a cable line" went to the model, which gave up.
    from sfagent.crew import Crew
    from sfagent.lines import LineBook
    from sfagent.llm import ScriptedChat
    import tempfile
    w, call = setup()
    w.fair_play = False
    r = build_production_line(call, w.advance, {"product": "wire"})
    w.advance(120)
    w.player = (r["storage"]["x"] + 10, r["storage"]["y"], 10.0)
    router = ToolRouter([McpServer("game", InProcessTransport(w)).connect()])
    crew = Crew(router, {"Rusty": ScriptedChat([])}, lines=LineBook(tempfile.mkdtemp()))
    crew.ensure_bots()
    w.bots["Rusty"].pos = (r["storage"]["x"] - 10, r["storage"]["y"], 10.0)  # within reach (the real mod has no bodies)
    w.say("Steve", "rusty expand this wire line into a cable line")
    crew.poll()
    [res] = crew.run_pending()
    text = " ".join(m["text"] for m in w.chat if m["sender"] == "Rusty")
    assert res.success and res.usage == {"advisor": 1} and "making Cable" in text and "Problems" not in text, text
    # The pretend game's boxes keep what they get, so check the new constructor and its belts instead of output.
    st = call("get_machine_status", near_x=r["storage"]["x"], near_y=r["storage"]["y"], near_z=10, radius_m=40)
    cable = [m for m in st["machines"] if m.get("recipe") == "Cable" or "Cable" in str(m.get("recipeProducts"))]
    assert cable and all(c["connected"] for c in cable[0]["connections"]), [(m["class"], m["x"], m["y"], m.get("recipe"), m.get("recipeProducts"), m["connections"]) for m in cable]
