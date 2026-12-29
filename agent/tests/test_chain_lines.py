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
