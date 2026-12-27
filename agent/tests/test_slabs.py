import json

from sfagent.crew import Crew
from sfagent.fakegame.world import FakeWorld, terrain_z
from sfagent.llm import ScriptedChat
from sfagent.mcp_client import InProcessTransport, McpServer, ToolRouter
from sfagent.slabs import build_foundation_slab, find_flat_area, slab_mode


def setup():
    clock = {"t": 0.0}
    w = FakeWorld(clock=lambda: clock["t"])
    w.inventory["Concrete"] = 5000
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


def test_foundations_snap_stack_and_stay_lightweight():
    w, _ = setup()
    r = g(w, "build", query="Foundation", x=1, y=1, z=0, grid=8, flat_z=16)
    assert r["at"] == {"x": 4.0, "y": 4.0, "z": 16.0}
    r = g(w, "build", query="Foundation", x=3, y=6, z=0, grid=8, flat_z=16.5)
    assert "Encroaching another foundation" in r["reasons"]
    assert g(w, "lightweight_list", x=4, y=4, radius_m=5)["total"] == 1
    assert g(w, "find_buildables", name="Foundation")["totalMatches"] == 0  # like the real game
    assert g(w, "get_ground_z", x=4, y=4)["groundZ_m"] == 16.0  # standing on the foundation
    # machines can go on top of a slab
    assert "built" in g(w, "build", query="Smelter", x=4, y=4, z=16)


def test_flat_slab_on_rolling_ground():
    w, router = setup()
    r = build_foundation_slab(gcall(router), w.advance, {"x": 0, "y": 100, "size_m": 48, "mode": "flat"})
    assert r["foundations"] == 36 and r["areaM2"] == 2304 and len(r["levelsM"]) == 1, r
    level = r["levelsM"][0]
    assert all(terrain_z(f["x"], f["y"]) <= level for f in w.foundations)  # nothing pokes through
    assert w.inventory["Concrete"] == 5000 - 180


def test_terrace_slab_steps_with_the_hill():
    w, router = setup()
    r = build_foundation_slab(gcall(router), w.advance, {"x": 150, "y": 220, "size_m": 64})
    assert r["foundations"] == 64 and len(r["levelsM"]) > 1, r
    assert all(lvl % 2 == 0 for lvl in r["levelsM"])
    # each foundation sits close to its own ground: hugs the terrain
    assert max(f["z"] - terrain_z(f["x"], f["y"]) for f in w.foundations) < 10


def test_slab_skips_the_lake_and_existing_foundations():
    w, router = setup()
    call = gcall(router)
    first = build_foundation_slab(call, w.advance, {"x": -260, "y": 50, "size_m": 48})
    assert first["skipped"].get("cliffOrWater", 0) > 0 and first["foundations"] > 0, first
    again = build_foundation_slab(call, w.advance, {"x": -260, "y": 50, "size_m": 48})
    assert again["foundations"] == 0 and again["skipped"]["alreadyBuilt"] == first["foundations"]


def test_find_flat_area_avoids_lake_buildings_and_slabs():
    w, router = setup()
    call = gcall(router)
    spots = find_flat_area(call, {"near_x": 0, "near_y": 0, "size_m": 48, "search_m": 150})["spots"]
    assert len(spots) == 3 and spots[0]["unevenM"] <= spots[-1]["unevenM"] + 3
    best = spots[0]
    build_foundation_slab(call, w.advance, {"x": best["x"], "y": best["y"], "size_m": 48})
    again = find_flat_area(call, {"near_x": 0, "near_y": 0, "size_m": 48, "search_m": 150})["spots"]
    assert (best["x"], best["y"]) not in {(s["x"], s["y"]) for s in again}
    near_gen = [s for s in again if abs(s["x"] - 20) < 30 and abs(s["y"] + 20) < 30]
    assert near_gen == []  # the coal generator stands there


def test_bot_slab_pays_walks_and_stops_when_out_of_concrete():
    w, router = setup()
    g(w, "spawn_bot", name="Rusty", x=0, y=0, z=10)
    g(w, "give_item", bot="Rusty", item="Concrete", count=170)  # 200 total = 40 foundations
    r = build_foundation_slab(gcall(router, "Rusty"), w.advance, {"x": 0, "y": 150, "size_m": 64}, bot="Rusty")
    assert r["foundations"] == 40 and r["skipped"]["noConcrete"] == 24, r
    assert w.bots["Rusty"].inventory["Concrete"] == 0 and w.claims == []


def test_slab_mode_lays_several_slabs():
    w, router = setup()
    lines = []
    r = slab_mode(gcall(router), w.advance, (0, 0), count=3, report=lines.append)
    assert r["slabs"] == 3 and r["foundations"] >= 90, r
    assert len(lines) == 3 and lines[0].startswith("Slab 1 of 3:")


def test_chat_slab_mode_needs_no_model():
    w, router = setup()

    def no_model(messages):
        raise AssertionError("slab mode should not need the model")

    crew = Crew(router, {"Rusty": ScriptedChat(no_model)})
    crew.ensure_bots()
    g(w, "give_item", bot="Rusty", item="Concrete", count=2000)
    w.say("Steve", "Rusty, slab mode 2")
    crew.poll()
    [res] = crew.run_pending()
    assert res.success and res.usage == {"slab_mode": 1}
    texts = [m["text"] for m in w.chat if m["sender"] == "Rusty"]
    assert any(t.startswith("Slab 2 of 2:") for t in texts)
    assert texts[-1].startswith("Slab mode done: 2 slabs")
