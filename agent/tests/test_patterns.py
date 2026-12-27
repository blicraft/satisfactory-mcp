import json

import pytest

from sfagent.crew import Crew
from sfagent.fakegame.world import FakeWorld
from sfagent.llm import Reply, ScriptedChat
from sfagent.loop import Agent
from sfagent.mcp_client import InProcessTransport, McpServer, ToolRouter
from sfagent.patterns import PatternLibrary, build_pattern, pattern_from_recording


def setup():
    clock = {"t": 0.0}
    w = FakeWorld(clock=lambda: clock["t"])
    return w, ToolRouter([McpServer("game", InProcessTransport(w)).connect()])


def g(w, tool, **a):
    return json.loads(w.call(tool, a)[1])


def gcall(router, bot=None):
    def call(tool, **a):
        spec = next((t for t in router.specs if t["name"] == tool), {})
        if bot and "bot" in spec.get("inputSchema", {}).get("properties", {}):
            a["bot"] = bot
        return json.loads(router.call(tool, a).text)
    return call


def stored(w, item):
    return sum(t.stored.get(item, 0) for t in w.things if t.kind.storage)


def play_iron_line(w):
    """What the player does by hand while the bot watches."""
    n = next(x for x in w.nodes if x["resource"] == "Iron Ore" and x["purity"] == "Normal")
    g(w, "build", query="Miner Mk.1", x=n["x"], y=n["y"], z=n["z"])
    g(w, "build", query="Smelter", x=n["x"] + 14, y=n["y"] + 3, z=n["z"])
    g(w, "build", query="Storage Container", x=n["x"] + 28, y=n["y"] + 3, z=n["z"])
    g(w, "build", query="Smelter", x=n["x"] + 14, y=n["y"] + 30, z=n["z"])
    g(w, "dismantle", x=n["x"] + 14, y=n["y"] + 30, z=n["z"])  # changed their mind: not part of the pattern
    ms = {m["class"]: m for m in g(w, "get_machine_status", near_x=n["x"], near_y=n["y"], near_z=n["z"], radius_m=40)["machines"]}
    mi, sm, st = ms["Build_MinerMk1_C"], ms["Build_SmelterMk1_C"], ms["Build_StorageContainerMk1_C"]
    o = lambda m: next(c for c in m["connections"] if c["dir"] == "out")
    i = lambda m: next(c for c in m["connections"] if c["dir"] == "in")
    for a, b in ((mi, sm), (sm, st)):
        g(w, "build_belt", from_x=o(a)["cx"], from_y=o(a)["cy"], from_z=o(a)["cz"], to_x=i(b)["cx"], to_y=i(b)["cy"], to_z=i(b)["cz"])
    g(w, "set_recipe", x=sm["x"], y=sm["y"], z=sm["z"], product="iron ingot")
    gen = g(w, "power_check", near_x=20, near_y=-20, radius_m=5)["generators"][0]["sockets"][0]
    p, q = mi["powerSockets"][0], sm["powerSockets"][0]
    g(w, "wire_chain", x1=gen["px"], y1=gen["py"], z1=gen["pz"], x2=p["px"], y2=p["py"], z2=p["pz"])
    g(w, "wire", x1=p["px"], y1=p["py"], z1=p["pz"], x2=q["px"], y2=q["py"], z2=q["pz"])
    return n


def record_iron_pattern(w, name="iron starter"):
    rid = g(w, "start_recording", who="player")["recording"]
    play_iron_line(w)
    return pattern_from_recording(g(w, "stop_recording", recording=rid), name, note="Steve's starter line")


def test_recording_becomes_pattern():
    w, _ = setup()
    pat = record_iron_pattern(w)
    assert pat["anchorResource"] == "Iron Ore" and pat["makes"] == ["Iron Ingot"]
    assert [p["query"] for p in pat["pieces"]] == ["Miner Mk.1", "Smelter", "Storage Container"]  # dismantled one dropped
    assert pat["pieces"][1]["dx"] == 14 and pat["pieces"][1]["dy"] == 3
    assert pat["belts"] == [{"from": 0, "out": 0, "to": 1, "in": 0, "tier": "Conveyor Belt Mk.1"},
                            {"from": 1, "out": 0, "to": 2, "in": 0, "tier": "Conveyor Belt Mk.1"}]
    assert pat["wires"] == [{"a": 0, "b": 1}] and pat["powerFromOutside"] == [0]
    assert len(json.dumps(pat)) < 1500  # small enough to keep many


def test_recording_only_watches_who_it_should():
    w, _ = setup()
    g(w, "spawn_bot", name="Rusty", x=0, y=0, z=10)
    rid = g(w, "start_recording", who="player")["recording"]
    g(w, "build", bot="Rusty", query="Smelter", x=5, y=5, z=10)
    g(w, "build", query="Smelter", x=0, y=60, z=10)
    events = g(w, "stop_recording", recording=rid)["events"]
    assert [e["by"] for e in events] == ["player"]


def test_player_pattern_rebuilt_elsewhere_works():
    w, router = setup()
    pat = record_iron_pattern(w)
    pure = next(x for x in w.nodes if x["resource"] == "Iron Ore" and x["purity"] == "Pure")
    r = build_pattern(gcall(router), w.advance, pat, {"node_x": pure["x"], "node_y": pure["y"], "node_z": pure["z"]})
    assert r["working"] and r["making"] == ["Iron Ingot"] and r["problems"] == [], r
    assert r["at"] == {"x": pure["x"], "y": pure["y"], "z": pure["z"]}


def test_bot_rebuilds_pattern_walking_and_paying_itself():
    w, router = setup()
    pat = record_iron_pattern(w)
    g(w, "spawn_bot", name="Rusty", x=0, y=0, z=10)
    r = build_pattern(gcall(router, "Rusty"), w.advance, pat, {}, bot="Rusty")
    assert r["working"] and r["claimStillHeld"] is None, r
    assert r["at"]["x"] == 300.0  # picked the free iron node by itself
    assert w.bots["Rusty"].inventory["Portable Miner"] == 1 and w.claims == []


def test_chat_watch_save_and_build_with_zero_model_calls(tmp_path):
    w, router = setup()

    def no_model(messages):
        raise AssertionError("a saved pattern by name should not need the model")

    lib = PatternLibrary(tmp_path / "patterns")
    crew = Crew(router, {"Rusty": ScriptedChat(no_model)}, patterns=lib)
    crew.ensure_bots()
    w.say("Steve", "Rusty, watch me")
    crew.poll()
    assert w.chat[-1]["text"].startswith("Watching.")
    play_iron_line(w)
    w.say("Steve", "Rusty, save that as iron starter")
    crew.poll()
    assert 'Saved "iron starter": 3 pieces, makes Iron Ingot, on Iron Ore' in w.chat[-1]["text"]
    assert lib.list()[0]["name"] == "iron starter"
    w.say("Steve", "Rusty, build iron starter")
    crew.poll()
    [result] = crew.run_pending()
    assert result.success and result.usage == {"pattern": 1}
    assert w.chat[-1] == {**w.chat[-1], "sender": "Rusty", "text": "Built iron starter, making Iron Ingot."}
    before = stored(w, "Iron Ingot")
    w.advance(60)
    assert stored(w, "Iron Ingot") - before == pytest.approx(60)  # both lines, 30/min each


def test_save_without_watch_and_agent_sees_patterns(tmp_path):
    w, router = setup()
    lib = PatternLibrary(tmp_path / "p")
    crew = Crew(router, {"Rusty": ScriptedChat(lambda m: Reply())}, patterns=lib)
    crew.ensure_bots()
    w.say("Steve", "Rusty, save that as nothing")
    crew.poll()
    assert w.chat[-1]["text"] == 'I wasn\'t watching. Say "watch me" first.'
    lib.save(record_iron_pattern(w))
    agent = Agent(router, ScriptedChat(lambda m: Reply()), "g", toolset="simple", patterns=lib)
    names = {t["name"] for t in agent.tool_specs()}
    assert {"list_patterns", "build_pattern"} <= names
    assert "iron starter (makes Iron Ingot on Iron Ore)" in agent.system_prompt()
