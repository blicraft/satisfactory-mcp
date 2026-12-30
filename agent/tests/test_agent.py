import json
import threading

import pytest

from sfagent.fakegame.server import make_server
from sfagent.fakegame.world import FakeWorld
from sfagent.knowledge import KnowledgeStore, record_from_dict
from sfagent.llm import Reply, ScriptedChat, ToolCall, to_openai_tools
from sfagent.loop import Agent
from sfagent.mcp_client import HttpTransport, InProcessTransport, McpError, McpServer, ToolRouter


def frozen_world():
    clock = {"t": 0.0}
    return FakeWorld(clock=lambda: clock["t"])


def call(world, name, **args):
    is_err, text = world.call(name, args)
    return is_err, json.loads(text)


# ---------- pretend game ----------

def test_tools_match_mod_schemas():
    w = frozen_world()
    names = [t["name"] for t in w.tools_list()]
    assert "build" in names and "build_belt" in names and "get_machine_status" in names
    assert len(names) == 54  # the mod (ground_grid added Dec 29) + 13 proposed companion tools
    err, r = call(w, "list_trains")
    assert err and "does not implement" in r["error"]
    err, r = call(w, "no_such_tool")
    assert err and r["error"] == "unknown tool: no_such_tool"


def test_belt_name_must_match_the_game():
    # Found in the real game: "Conveyor Belt Mk1" matches nothing there; the name has a dot.
    w = frozen_world()
    err, r = call(w, "build_belt", from_x=0, from_y=0, from_z=0, to_x=1, to_y=0, to_z=0, query="Conveyor Belt Mk1")
    assert r["error"] == "no belt recipe matched"
    from sfagent.macros import BELT_QUERY
    err, r = call(w, "build_belt", from_x=0, from_y=0, from_z=0, to_x=1, to_y=0, to_z=0, query=BELT_QUERY)
    assert r.get("error") != "no belt recipe matched"


def build_iron_line(w):
    """The sequence a competent player (or model) would run."""
    err, nodes = call(w, "get_resource_nodes")
    iron = next(n for n in nodes["nodes"] if n["resource"] == "Iron Ore" and n["purity"] == "Normal")
    err, r = call(w, "build", query="Miner Mk.1", x=iron["x"] + 1, y=iron["y"], z=iron["z"])
    assert not err and r["built"] == "Build_MinerMk1_C", r
    sx, sy, sz = iron["x"] + 15, iron["y"], iron["z"]
    err, r = call(w, "build_many", items=[
        {"query": "Smelter", "x": sx, "y": sy, "z": sz},
        {"query": "Smelter", "x": sx, "y": sy + 10, "z": sz},
        {"query": "Storage Container", "x": sx + 15, "y": sy, "z": sz},
    ])
    assert r["built"] == 3, r
    err, st = call(w, "get_machine_status", near_x=iron["x"], near_y=iron["y"], near_z=iron["z"], radius_m=60)
    by = {}
    for m in st["machines"]:
        by.setdefault(m["class"], []).append(m)
    miner, smelter, storage = by["Build_MinerMk1_C"][0], by["Build_SmelterMk1_C"][0], by["Build_StorageContainerMk1_C"][0]
    out = lambda m: next(c for c in m["connections"] if c["dir"] == "out")
    inn = lambda m: next(c for c in m["connections"] if c["dir"] == "in")
    for a, b in ((miner, smelter), (smelter, storage)):
        o, i = out(a), inn(b)
        err, r = call(w, "build_belt", from_x=o["cx"], from_y=o["cy"], from_z=o["cz"], to_x=i["cx"], to_y=i["cy"], to_z=i["cz"])
        assert not err, r
    err, r = call(w, "set_recipe", x=smelter["x"], y=smelter["y"], z=smelter["z"], product="iron ingot")
    assert r == {"recipeSet": True, "machine": "Build_SmelterMk1_C", "product": "Iron Ingot"}
    err, pw = call(w, "power_check", near_x=20, near_y=-20, radius_m=10)
    gen = pw["generators"][0]["sockets"][0]
    # The generator is about 117 m away and one power line reaches 100 m, so a direct wire fails...
    s = miner["powerSockets"][0]
    err, r = call(w, "wire", x1=gen["px"], y1=gen["py"], z1=gen["pz"], x2=s["px"], y2=s["py"], z2=s["pz"])
    assert err and "longer than" in r["reason"]
    # ...and wire_chain places poles along the way, like the mod does.
    err, r = call(w, "wire_chain", x1=gen["px"], y1=gen["py"], z1=gen["pz"], x2=s["px"], y2=s["py"], z2=s["pz"])
    assert not err and r["sameCircuit"] and r["poles"] == 4, r
    s2 = smelter["powerSockets"][0]
    err, r = call(w, "wire", x1=s["px"], y1=s["py"], z1=s["pz"], x2=s2["px"], y2=s2["py"], z2=s2["pz"])
    assert not err and r["sameCircuit"], r
    return iron, smelter, storage


def test_iron_line_produces_ingots():
    w = frozen_world()
    iron, smelter, storage = build_iron_line(w)
    w.advance(120)
    err, st = call(w, "get_machine_status", near_x=smelter["x"], near_y=smelter["y"], near_z=smelter["z"], radius_m=1)
    out = next(c for c in st["machines"][0]["connections"] if c["dir"] == "out")
    assert out["carries"] == "Iron Ingot"
    err, st = call(w, "get_machine_status", near_x=storage["x"], near_y=storage["y"], near_z=storage["z"], radius_m=1)
    assert st["machines"][0]["storedItems"]["Iron Ingot"] == 60  # 30/min for 2 minutes
    err, pw = call(w, "power_check", near_x=iron["x"], near_y=iron["y"], radius_m=40)
    working = sorted(c["owner"] for c in pw["powerConsumers"] if c["actual"] > 0)
    assert working == ["Build_MinerMk1_C", "Build_SmelterMk1_C"]  # the second smelter has no power or recipe


def test_unpowered_line_makes_nothing():
    w = frozen_world()
    err, nodes = call(w, "get_resource_nodes")
    iron = nodes["nodes"][0]
    call(w, "build", query="Miner Mk.1", x=iron["x"], y=iron["y"], z=iron["z"])
    w.advance(60)
    err, st = call(w, "get_machine_status", near_x=iron["x"], near_y=iron["y"], near_z=iron["z"], radius_m=1)
    assert "carries" not in st["machines"][0]["connections"][0]


def test_placement_rules_and_costs():
    w = frozen_world()
    err, r = call(w, "build", query="Miner Mk.1", x=0, y=0, z=10)
    assert err and "free resource node" in r["reasons"]
    err, r = call(w, "build", query="Smelter", x=0, y=50, z=10, dry_run=True)
    assert r == {"dryRun": True, "valid": True, "reasons": "", "at": {"x": 0.0, "y": 50.0, "z": 10.0}}
    before = w.inventory["Wire"]
    call(w, "build", query="Smelter", x=0, y=50, z=10)
    assert w.inventory["Wire"] == before - 8
    err, r = call(w, "build", query="Smelter", x=1, y=51, z=10)
    assert err and "Encroaching" in r["reasons"]
    w.inventory["Wire"] = 0
    err, r = call(w, "build", query="Smelter", x=0, y=90, z=10)
    assert err and "Not enough materials" in r["reasons"]


def test_dismantle_refunds_and_frees_node():
    w = frozen_world()
    n = w.nodes[0]
    call(w, "build", query="Miner Mk.1", x=n["x"], y=n["y"], z=n["z"])
    assert n["occupied"]
    err, r = call(w, "dismantle", x=n["x"], y=n["y"], z=n["z"], apply=False)
    assert r["apply"] is False and n["occupied"]
    err, r = call(w, "dismantle", x=n["x"], y=n["y"], z=n["z"])
    assert r["dismantled"] == "Build_MinerMk1_C" and r["gone"] and r["refunded"] and not n["occupied"]


# ---------- MCP over HTTP, same shape as the mod ----------

@pytest.fixture
def http_game():
    world = frozen_world()
    srv, token = make_server(world, port=0, token="t0ken")
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/mcp"
    yield world, url, token
    srv.shutdown()


def test_http_client_round_trip(http_game):
    world, url, token = http_game
    s = McpServer("game", HttpTransport(url, token)).connect()
    assert s.is_pretend and len(s.tools) == 54
    r = s.call("get_player_state", {})
    assert not r.is_error and json.loads(r.text)["positionMeters"]["z"] == 10.0
    r = s.call("build", {"query": "Smelter", "x": 1, "y": 1, "z": 10, "dry_run": True})
    assert json.loads(r.text)["valid"] is True


def test_http_rejects_bad_token(http_game):
    world, url, token = http_game
    with pytest.raises(McpError, match="401"):
        McpServer("game", HttpTransport(url, "wrong")).connect()


def test_router_prefixes_clashing_names():
    a = McpServer("game", InProcessTransport(frozen_world())).connect()
    b = McpServer("modeler", InProcessTransport(frozen_world())).connect()
    r = ToolRouter([a, b])
    names = [t["name"] for t in r.specs]
    assert "build" in names and "modeler__build" in names
    assert json.loads(r.call("nope", {}).text)["error"] == "unknown tool: nope"


def test_openai_tool_conversion():
    tools = to_openai_tools([{"name": "x", "description": "d", "inputSchema": {"type": "object", "properties": {}}}])
    assert tools == [{"type": "function", "function": {"name": "x", "description": "d", "parameters": {"type": "object", "properties": {}}}}]


# ---------- the agent loop ----------

def scripted_player():
    """A deterministic 'model' that plays like a careful LLM would: look, build, connect, verify, finish.
    It reads the tool results in the conversation, so it exercises the loop's plumbing for real."""
    state = {"step": 0}
    n = iter(range(1, 10_000))

    def tc(name, **args):
        return ToolCall(id=f"call_{next(n)}", name=name, arguments=args)

    def last_results(messages):
        out = []
        for m in reversed(messages):
            if m["role"] != "tool":
                break
            out.insert(0, json.loads(m["content"].removeprefix("ERROR ")))
        return out

    def policy(messages):
        s = state["step"]
        state["step"] += 1
        res = last_results(messages)
        if s == 0:
            return Reply("Looking around first.", [tc("get_player_state"), tc("get_resource_nodes"), tc("search_knowledge", query="iron ingot")])
        if s == 1:
            iron = next(x for x in res[1]["nodes"] if x["resource"] == "Iron Ore" and x["purity"] == "Normal")
            state["iron"] = iron
            x, y, z = iron["x"], iron["y"], iron["z"]
            return Reply("Placing a miner, a smelter and storage.", [tc("build_many", items=[
                {"query": "Miner Mk.1", "x": x, "y": y, "z": z},
                {"query": "Smelter", "x": x + 15, "y": y, "z": z},
                {"query": "Storage Container", "x": x + 30, "y": y, "z": z}])])
        if s == 2:
            assert res[0]["built"] == 3
            i = state["iron"]
            return Reply("", [tc("get_machine_status", near_x=i["x"], near_y=i["y"], near_z=i["z"], radius_m=60),
                              tc("power_check", near_x=i["x"], near_y=i["y"], radius_m=400)])
        if s == 3:
            ms = {m["class"]: m for m in res[0]["machines"]}
            gen = res[1]["generators"][0]["sockets"][0]
            mi, sm, sto = ms["Build_MinerMk1_C"], ms["Build_SmelterMk1_C"], ms["Build_StorageContainerMk1_C"]
            state["smelter"] = sm
            o = lambda m: next(c for c in m["connections"] if c["dir"] == "out")
            ii = lambda m: next(c for c in m["connections"] if c["dir"] == "in")
            calls = []
            for a, b in ((mi, sm), (sm, sto)):
                calls.append(tc("build_belt", from_x=o(a)["cx"], from_y=o(a)["cy"], from_z=o(a)["cz"],
                                to_x=ii(b)["cx"], to_y=ii(b)["cy"], to_z=ii(b)["cz"]))
            calls.append(tc("set_recipe", x=sm["x"], y=sm["y"], z=sm["z"], product="Iron Ingot"))
            p, q = mi["powerSockets"][0], sm["powerSockets"][0]
            calls.append(tc("wire_chain", x1=gen["px"], y1=gen["py"], z1=gen["pz"], x2=p["px"], y2=p["py"], z2=p["pz"]))
            calls.append(tc("wire", x1=p["px"], y1=p["py"], z1=p["pz"], x2=q["px"], y2=q["py"], z2=q["pz"]))
            calls.append(tc("dismantle", x=0, y=0, z=0))  # should be refused by the loop's guardrail
            return Reply("Connecting belts and power.", calls)
        if s == 4:
            assert "not allowed" in res[-1]["error"]
            return Reply("Letting it run.", [tc("wait", seconds=60)])
        if s == 5:
            sm = state["smelter"]
            return Reply("", [tc("get_machine_status", near_x=sm["x"], near_y=sm["y"], near_z=sm["z"], radius_m=1)])
        out = next(c for c in res[0]["machines"][0]["connections"] if c["dir"] == "out")
        ok = out.get("carries") == "Iron Ingot"
        return Reply("", [tc("finish", success=ok, summary="Iron ingots are flowing into storage." if ok else "No ingots yet.")])

    return ScriptedChat(policy)


def test_agent_loop_builds_working_line(tmp_path):
    world = frozen_world()
    router = ToolRouter([McpServer("game", InProcessTransport(world)).connect()])
    kb = KnowledgeStore(tmp_path / "kb.sqlite3")
    rid = kb.add(record_from_dict({"kind": "tip", "topic": "iron", "text": "One normal iron node feeds two smelters.", "source": {"ref": "dQw4w9WgXcQ"}}))
    kb.set_status(rid, "approved")
    log = tmp_path / "run.jsonl"
    agent = Agent(router, scripted_player(), "Build a working iron ingot line", knowledge=kb, log_path=log)
    assert "two smelters" in agent.system_prompt()
    result = agent.run()
    assert result.finished and result.success, result
    assert result.summary == "Iron ingots are flowing into storage."
    stored = [t.stored for t in world.things if t.kind.storage][0]
    assert stored["Iron Ingot"] == 30  # 60 s at 30/min
    events = [json.loads(l) for l in log.read_text().splitlines()]
    assert events[0]["event"] == "start" and events[-1]["event"] == "finish"
    assert "dismantle" not in events[0]["tools"]


def test_survival_mode_hides_cheats():
    router = ToolRouter([McpServer("game", InProcessTransport(frozen_world())).connect()])
    names = {s["name"] for s in Agent(router, ScriptedChat(lambda m: Reply()), "g", creative=False).tool_specs()}
    assert "give_item" not in names and "teleport_player" not in names and "build" in names and "finish" in names
    names = {s["name"] for s in Agent(router, ScriptedChat(lambda m: Reply()), "g", allow={"dismantle"}).tool_specs()}
    assert "dismantle" in names


def test_agent_stops_when_model_stops_using_tools():
    router = ToolRouter([McpServer("game", InProcessTransport(frozen_world())).connect()])
    chat = ScriptedChat(lambda m: Reply("I think I'm done."))
    r = Agent(router, chat, "g").run()
    assert not r.finished and chat.calls == 3


def test_agent_step_budget():
    router = ToolRouter([McpServer("game", InProcessTransport(frozen_world())).connect()])
    chat = ScriptedChat(lambda m: Reply("", [ToolCall("c", "get_game_info", {})]))
    r = Agent(router, chat, "g", max_steps=4).run()
    assert not r.finished and r.steps == 4 and r.summary == "step budget used up"
