import json

from sfagent.crew import Crew, parse_order
from sfagent.fakegame.world import FakeWorld
from sfagent.llm import Reply, ScriptedChat, ToolCall
from sfagent.loop import Agent
from sfagent.mcp_client import InProcessTransport, McpServer, ToolRouter


def setup():
    clock = {"t": 0.0}
    world = FakeWorld(clock=lambda: clock["t"])
    router = ToolRouter([McpServer("game", InProcessTransport(world)).connect()])
    return world, router


def call(world, tool, **args):
    err, text = world.call(tool, args)
    return err, json.loads(text)


# ---------- chat parsing ----------

def test_parse_order():
    bots = ["Rusty", "Sparky"]
    assert parse_order("Rusty, build two smelters", bots) == ("Rusty", "build two smelters")
    assert parse_order("@sparky wire the miners", bots) == ("Sparky", "wire the miners")
    assert parse_order("rusty: status", bots) == ("Rusty", "status")
    assert parse_order("Team, build a copper line", bots) == (None, "build a copper line")
    assert parse_order("all good, thanks", bots) is None
    assert parse_order("all: grab coal", bots) == (None, "grab coal")
    assert parse_order("nice weather in the swamp", bots) is None
    assert parse_order("Rusty", bots) == ("Rusty", "")  # a bare name gets a hello and some help
    # Steve's real messages that got no answer:
    assert parse_order("hi rusty", bots) == ("Rusty", "hi")
    assert parse_order("rust?", bots) == ("Rusty", "?")
    assert parse_order("rust what should we do?", bots) == ("Rusty", "what should we do?")
    assert parse_order("what next, Sparky?", bots) == ("Sparky", "what next")
    assert parse_order("the pipes rust in the rain", bots) is None  # a short form only at the start or end


# ---------- pretend-game rules for bots ----------

def test_bot_reach_claims_and_own_inventory():
    w, _ = setup()
    call(w, "spawn_bot", name="Rusty", x=0, y=0, z=10)
    call(w, "spawn_bot", name="Sparky", x=5, y=0, z=10)
    node = w.nodes[0]  # iron, about 126 m from spawn
    err, r = call(w, "build", bot="Rusty", query="Miner Mk.1", x=node["x"], y=node["y"], z=node["z"])
    assert err and "walk within 30 m" in r["reasons"]
    err, r = call(w, "claim_area", bot="Rusty", x=node["x"], y=node["y"], radius_m=30, purpose="iron line")
    assert not err and r["claimed"]["id"] == 1
    err, r = call(w, "claim_area", bot="Sparky", x=node["x"] + 20, y=node["y"], radius_m=20)
    assert err and "overlaps Rusty's claim 1" in r["error"]
    err, r = call(w, "bot_move", bot="Rusty", x=node["x"], y=node["y"], z=node["z"])
    assert r["etaSeconds"] > 15
    w.advance(r["etaSeconds"] + 1)
    plates = w.bots["Rusty"].inventory["Iron Plate"]
    player_plates = w.inventory["Iron Plate"]
    err, r = call(w, "build", bot="Rusty", query="Miner Mk.1", x=node["x"], y=node["y"], z=node["z"])
    assert not err, r
    assert w.bots["Rusty"].inventory["Iron Plate"] == plates - 10 and w.inventory["Iron Plate"] == player_plates
    # Sparky walks over but can't build inside Rusty's claim; the human player can.
    call(w, "bot_move", bot="Sparky", x=node["x"] + 10, y=node["y"], z=node["z"])
    w.advance(30)
    err, r = call(w, "build", bot="Sparky", query="Smelter", x=node["x"] + 10, y=node["y"], z=node["z"])
    assert err and "inside Rusty's claimed area" in r["reasons"]
    err, r = call(w, "build", query="Smelter", x=node["x"] + 10, y=node["y"], z=node["z"])
    assert not err
    err, r = call(w, "release_area", bot="Sparky", claim_id=1)
    assert err and "belongs to Rusty" in r["error"]
    err, r = call(w, "release_area", bot="Rusty", claim_id=1)
    assert r == {"released": 1}


def test_chat_round_trip():
    w, _ = setup()
    call(w, "send_chat_message", sender="Steve", text="hello")
    call(w, "send_chat_message", sender="Rusty", text="hi Steve")
    err, r = call(w, "get_chat_messages", since_id=1)
    assert [m["text"] for m in r["messages"]] == ["hi Steve"] and r["lastId"] == 2


def test_bot_agent_hides_and_fills_bot_argument():
    w, router = setup()
    call(w, "spawn_bot", name="Rusty", x=0, y=0, z=10)
    seen = {}

    def policy(messages):
        if "tools" not in seen:
            return Reply("", [ToolCall("a", "bot_set_task", {"task": "testing"}), ToolCall("b", "send_chat_message", {"text": "hello"})])
        return Reply("", [ToolCall("c", "finish", {"success": True, "summary": "ok"})])

    class Spy(ScriptedChat):
        def complete(self, messages, tools):
            r = super().complete(messages, tools)
            seen["tools"] = tools
            return r

    agent = Agent(router, Spy(policy), "test", bot="Rusty")
    specs = {t["name"]: t for t in agent.tool_specs()}
    assert "bot" not in specs["build"]["inputSchema"]["properties"]
    assert "sender" not in specs["send_chat_message"]["inputSchema"]["properties"]
    assert "teleport_player" not in specs and "spawn_bot" not in specs
    assert "You are Rusty" in agent.system_prompt()
    assert agent.run().success
    assert w.bots["Rusty"].task == "testing"
    assert w.chat[-1]["sender"] == "Rusty" and w.chat[-1]["text"] == "hello"


# ---------- two bots taking orders from chat ----------

def line_builder(resource, product, purity="Normal"):
    """A scripted bot 'model': claim, walk, build a miner+smelter+storage line, power it, verify, release."""
    st = {"s": 0}
    ids = iter(range(10_000))

    def tc(name, **a):
        return ToolCall(f"{resource[:2]}{next(ids)}", name, a)

    def results(messages):
        out = []
        for m in reversed(messages):
            if m["role"] != "tool":
                break
            out.insert(0, json.loads(m["content"].removeprefix("ERROR ")))
        return out

    def policy(messages):
        s = st["s"]
        st["s"] += 1
        r = results(messages)
        if s == 0:
            return Reply("", [tc("get_resource_nodes"), tc("list_claims")])
        if s == 1:
            n = next(x for x in r[0]["nodes"] if x["resource"] == resource and x["purity"] == purity)
            st["n"] = n
            return Reply("", [tc("claim_area", x=n["x"] + 12, y=n["y"], radius_m=25, purpose=f"{product} line"),
                              tc("bot_move", x=n["x"] + 8, y=n["y"], z=n["z"])])
        if s == 2:
            st["claim"] = r[0]["claimed"]["id"]
            return Reply("", [tc("wait", seconds=r[1]["etaSeconds"] + 1)])
        if s == 3:
            n = st["n"]
            return Reply("", [tc("build_many", items=[
                {"query": "Miner Mk.1", "x": n["x"], "y": n["y"], "z": n["z"]},
                {"query": "Smelter", "x": n["x"] + 12, "y": n["y"], "z": n["z"]},
                {"query": "Storage Container", "x": n["x"] + 24, "y": n["y"], "z": n["z"]}])])
        if s == 4:
            assert r[0]["built"] == 3, r
            n = st["n"]
            return Reply("", [tc("get_machine_status", near_x=n["x"], near_y=n["y"], near_z=n["z"], radius_m=30),
                              tc("power_check", near_x=20, near_y=-20, radius_m=5)])
        if s == 5:
            ms = {m["class"]: m for m in r[0]["machines"]}
            mi, sm, sto = ms["Build_MinerMk1_C"], ms["Build_SmelterMk1_C"], ms["Build_StorageContainerMk1_C"]
            st["sm"] = sm
            gen = r[1]["generators"][0]["sockets"][0]
            o = lambda m: next(c for c in m["connections"] if c["dir"] == "out")
            i = lambda m: next(c for c in m["connections"] if c["dir"] == "in")
            p, q = mi["powerSockets"][0], sm["powerSockets"][0]
            calls = [tc("build_belt", from_x=o(a)["cx"], from_y=o(a)["cy"], from_z=o(a)["cz"],
                        to_x=i(b)["cx"], to_y=i(b)["cy"], to_z=i(b)["cz"]) for a, b in ((mi, sm), (sm, sto))]
            calls += [tc("set_recipe", x=sm["x"], y=sm["y"], z=sm["z"], product=product),
                      tc("wire_chain", x1=gen["px"], y1=gen["py"], z1=gen["pz"], x2=p["px"], y2=p["py"], z2=p["pz"]),
                      tc("wire", x1=p["px"], y1=p["py"], z1=p["pz"], x2=q["px"], y2=q["py"], z2=q["pz"]),
                      tc("wait", seconds=60)]
            return Reply("", calls)
        if s == 6:
            assert all("error" not in x for x in r), r
            sm = st["sm"]
            return Reply("", [tc("get_machine_status", near_x=sm["x"], near_y=sm["y"], near_z=sm["z"], radius_m=1),
                              tc("release_area", claim_id=st["claim"])])
        out = next(c for c in r[0]["machines"][0]["connections"] if c["dir"] == "out")
        ok = out.get("carries") == product
        return Reply("", [tc("finish", success=ok, summary=f"{product} line is running." if ok else "Not flowing yet.")])

    return ScriptedChat(policy)


def test_crew_takes_chat_orders_and_works_side_by_side():
    w, router = setup()
    events = []
    build = line_builder("Iron Ore", "Iron Ingot")
    # the first call only asks what the player meant (understand.py): no ready-made job for a named node
    rusty = ScriptedChat(lambda m: Reply("{}") if "You are the ears" in str(m[0]["content"]) else build.policy(m))
    crew = Crew(router, {"Rusty": rusty,
                         "Sparky": line_builder("Copper Ore", "Copper Ingot")}, on_event=events.append)
    crew.ensure_bots()
    assert set(w.bots) == {"Rusty", "Sparky"}
    w.say("Steve", "Rusty, build an iron ingot line on the normal iron node")
    w.say("Steve", "all good so far")  # not an order
    w.say("Steve", "Team, build a copper ingot line")  # goes to a free bot: Sparky
    w.say("Steve", "Sparky, status")
    orders = crew.poll()
    assert [(o.bot, o.text) for o in orders] == [("Rusty", "build an iron ingot line on the normal iron node"),
                                                 ("Sparky", "build a copper ingot line")]
    assert w.chat[-1] == {**w.chat[-1], "sender": "Sparky"}  # answered the status question
    results = crew.run_pending()
    assert [r.success for r in results] == [True, True], results
    texts = [(m["sender"], m["text"]) for m in w.chat]
    assert ("Rusty", "On it: build an iron ingot line on the normal iron node") in texts
    assert ("Rusty", "Iron Ingot line is running.") in texts
    # "build a copper ingot line" is plain enough for the no-model fast path (no tokens)
    assert any(s == "Sparky" and t.startswith("Built a Copper Ingot line") for s, t in texts), texts
    assert w.claims == []  # both released their areas
    assert {b.task for b in w.bots.values()} == {"idle"}
    stored = sorted(next(iter(t.stored)) for t in w.things if t.kind.storage and t.stored)
    assert stored == ["Copper Ingot", "Iron Ingot"]


def test_crew_stop_order():
    w, router = setup()
    crew = Crew(router, {"Rusty": ScriptedChat(lambda m: Reply("", [ToolCall("x", "get_game_info", {})]))},
                agent_kwargs={"max_steps": 50})
    crew.ensure_bots()
    w.say("Steve", "Rusty, survey the area")
    crew.poll()
    worker = crew.workers["Rusty"]
    order = worker.jobs.get()
    worker.stop.set()  # what "Rusty, stop" does while a job runs
    crew.workers["Rusty"].stop = worker.stop
    result = Agent(router, worker.model, order.text, bot="Rusty", should_stop=worker.stop.is_set).run()
    assert result.summary == "stopped by the player"
    w.say("Steve", "rusty, stop")
    crew.poll()
    assert w.chat[-1]["text"] == "Stopping."


def test_line_order_with_here_skips_the_model():
    # Real chat (Dec 29): "rusty build a wire line here" missed the fast path and went to the model, which built
    # a dead line on a steep node before a working one 1 km away.
    from sfagent.crew import BUILD_LINE_RE
    for t in ("build a wire line here", "build a wire line over here please", "make a screw line near me",
              "put a wire line here", "place a copper ingot line", "add another screw line", "set up a cable line"):
        assert BUILD_LINE_RE.match(t), t


def test_a_line_here_uses_the_nearest_node_and_picks_up_its_portable_miner():
    # Real chat (Dec 29): "rusty put a wire line here" next to a Pure copper node with two Portable Miners on it
    # went 1 km away; Steve: "if there's a portable miner on the copper node remove it and build".
    import math
    w, router = setup()
    crew = Crew(router, {"Rusty": ScriptedChat([])})
    crew.ensure_bots()
    node = next(n for n in w.nodes if n["resource"] == "Copper Ore")
    w.player = (node["x"] + 20, node["y"], 10.0)
    w.portables.append({"resource": "Copper Ore", "x": node["x"], "y": node["y"], "holds": 40, "since": w.now()})
    before = w.inventory.get("Portable Miner", 0)
    w.say("Steve", "rusty put a copper ingot line here")
    crew.poll()
    [r] = crew.run_pending()
    text = " ".join(m["text"] for m in w.chat if m["sender"] == "Rusty")
    assert r.usage == {"line": 1} and "picked up 1 Portable Miner" in text, text
    miners = [t for t in w.things if t.kind.cls == "Build_MinerMk1_C"]
    assert miners and math.dist(miners[0].pos[:2], (node["x"], node["y"])) < 1 and not w.portables
    assert w.inventory.get("Portable Miner", 0) == before + 1
