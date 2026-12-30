import json

from sfagent.bench import SCENARIOS, report, run_bench, run_scenario
from sfagent.fakegame.world import FakeWorld
from sfagent.llm import Reply, ScriptedChat, ToolCall
from sfagent.loop import Agent
from sfagent.macros import build_production_line, summarize_area
from sfagent.mcp_client import InProcessTransport, McpServer, ToolRouter


def setup():
    clock = {"t": 0.0}
    w = FakeWorld(clock=lambda: clock["t"])
    return w, ToolRouter([McpServer("game", InProcessTransport(w)).connect()])


def game_call(router, bot=None):
    def call(tool, **a):
        spec = next((t for t in router.specs if t["name"] == tool), {})
        if bot and "bot" in spec.get("inputSchema", {}).get("properties", {}):
            a["bot"] = bot
        return json.loads(router.call(tool, a).text)
    return call


def stored(w, item):
    return sum(t.stored.get(item, 0) for t in w.things if t.kind.storage)


def test_line_macro_two_smelters_make_60_per_min():
    w, router = setup()
    r = build_production_line(game_call(router), w.advance, {"product": "iron ingot"})
    assert r["machines"] == 2 and r["machinesProducing"] == 2 and r["expectedPerMin"] == 60, r
    assert r["node"]["purity"] == "Pure" or r["node"]["purity"] == "Normal"
    before = stored(w, "Iron Ingot")
    w.advance(60)
    assert round(stored(w, "Iron Ingot") - before) == 60
    assert r["problems"] == []


def test_line_macro_under_no_power_skips_wiring_and_reports_storage():
    # Found in the real game: with the No Power setting on, the macro still tried to wire and
    # reported "no power", and it couldn't tell whether ingots reached storage.
    w, router = setup()
    w.no_power = True
    call = game_call(router)
    r = build_production_line(call, w.advance, {"product": "iron ingot"})
    assert r["machinesProducing"] == r["machines"] == 2 and r["problems"] == [], r
    assert not any(t.kind.cls == "Build_PowerPoleMk1_C" for t in w.things)  # nothing was wired
    assert r["storage"]["holds"].get("Iron Ingot", 0) > 0
    st = call("get_machine_status", near_x=r["storage"]["x"], near_y=r["storage"]["y"], near_z=r["storage"]["z"], radius_m=40)
    assert st["noPower"] is True
    smelters = [m for m in st["machines"] if m["class"] == "Build_SmelterMk1_C"]
    assert smelters and all(m["producing"] and m["hasPower"] for m in smelters)


def test_line_macro_respects_node_limits_and_unknowns():
    w, router = setup()
    call = game_call(router)
    r = build_production_line(call, w.advance, {"product": "Concrete"})
    assert r["machines"] == 1 and r["machinesProducing"] == 1  # impure limestone feeds one constructor
    r = build_production_line(call, w.advance, {"product": "Iron Plate"})  # chains back to the ore now
    assert [st["makes"] for st in r["stages"]] == ["Iron Ingot", "Iron Plate"] and r["machinesProducing"] == r["machines"], r
    r = build_production_line(call, w.advance, {"product": "Unobtainium"})
    assert "unknown product" in r["error"]


def test_line_macro_as_bot_claims_walks_and_releases():
    w, router = setup()
    w.call("spawn_bot", {"name": "Rusty", "x": 0, "y": 0, "z": 10})
    r = build_production_line(game_call(router, "Rusty"), w.advance, {"product": "Copper Ingot"}, bot="Rusty")
    assert r["machinesProducing"] == 2 and r["claimStillHeld"] is None, r
    assert w.claims == []
    assert w.bots["Rusty"].inventory["Iron Plate"] < 60  # paid from Rusty's backpack


def test_summarize_area_flags_problems():
    w, router = setup()
    call = game_call(router)
    call("build", query="Smelter", x=0, y=50, z=10)
    s = summarize_area(call, {"x": 0, "y": 50, "z": 10, "radius_m": 10})
    assert s["counts"] == {"smelter": 1}
    assert {"smelter at 0,50: no recipe", "smelter at 0,50: output not belted", "smelter at 0,50: input not belted"} <= set(s["problems"])


def test_simple_toolset_is_small_and_cheaper():
    w, router = setup()
    full = Agent(router, ScriptedChat(lambda m: Reply()), "g")
    simple = Agent(router, ScriptedChat(lambda m: Reply()), "g", toolset="simple")
    names = {t["name"] for t in simple.tool_specs()}
    assert names == {"get_player_state", "get_resource_nodes", "build_production_line", "summarize_area", "finish",
                     "wait", "send_chat_message", "list_claims", "bot_state", "find_flat_area", "build_foundation_slab",
                     "get_progress", "notify_player",
                     # Dec 30, what Rusty asked for (the pretend game has these mod tools too)
                     "place_machine", "connect", "build_factory", "set_recipe"} | (names & {"stash", "hands"})
    # a third, not a quarter, since Dec 30: Steve had us build the place/connect/factory tools Rusty asked for
    assert len(json.dumps(simple.tool_specs())) < len(json.dumps(full.tool_specs())) / 3
    assert len(simple.system_prompt()) < len(full.system_prompt())


def test_compact_results_and_history_trimming():
    assert Agent.compact_text('{"a": 1.23456, "b": [], "c": null, "d": {"e": 0.012345}}') == '{"a":1.2,"d":{"e":0.01}}'
    assert Agent.compact_text("not json") == "not json"
    w, router = setup()
    agent = Agent(router, ScriptedChat(lambda m: Reply()), "g", keep_recent_results=1)
    msgs = [{"role": "tool", "content": "x" * 500}, {"role": "tool", "content": "y" * 500}]
    agent._trim_history(msgs)
    assert msgs[0]["content"].startswith("[older result, 500 chars, trimmed]") and msgs[1]["content"] == "y" * 500


def macro_player(product):
    steps = iter([
        Reply("", [ToolCall("a", "build_production_line", {"product": product})]),
        Reply("", [ToolCall("b", "finish", {"success": True, "summary": f"{product} line built."})]),
    ])
    return ScriptedChat(lambda m: next(steps))


def test_bench_scores_good_and_bad_players(tmp_path):
    sc = next(s for s in SCENARIOS if s.name == "iron_60")
    good = run_scenario(sc, macro_player("Iron Ingot"), "scripted-good", "simple")
    assert good.success and good.score == 1.0 and good.rate_per_min == 60.0 and good.steps == 2
    bad = run_scenario(sc, ScriptedChat(lambda m: Reply("", [ToolCall("x", "finish", {"success": True, "summary": "done!"})])),
                       "scripted-liar", "simple")
    assert not bad.success and bad.score == 0.0  # saying it's done doesn't count; storage is measured
    bot = run_scenario(next(s for s in SCENARIOS if s.name == "bot_copper"), macro_player("Copper Ingot"), "scripted", "simple")
    assert bot.success and bot.notes == []
    out = tmp_path / "bench.jsonl"
    rows = run_bench({"scripted": lambda: macro_player("Iron Ingot")}, ["simple", "full"], only=["iron_line", "wire"], out=out)
    assert [(r.scenario, r.toolset) for r in rows] == [("iron_line", "simple"), ("iron_line", "full"), ("wire", "full")]
    text = report([json.loads(l) for l in out.read_text().splitlines()])
    assert "scripted" in text and "tokens/pass" in text
