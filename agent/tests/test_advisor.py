"""The bot as an experienced teammate: it suggests a plan in chat and carries out what the player agrees to."""
from sfagent import advisor
from sfagent.crew import Crew
from sfagent.fakegame.world import FakeWorld
from sfagent.llm import ScriptedChat
from sfagent.mcp_client import InProcessTransport, McpServer, ToolRouter


def setup():
    clock = {"t": 0.0}
    w = FakeWorld(clock=lambda: clock["t"])
    w.fair_play = True
    w.player = (-150.0, -40.0, 10.0)  # near the Limestone node
    router = ToolRouter([McpServer("game", InProcessTransport(w)).connect()])
    crew = Crew(router, {"Rusty": ScriptedChat([])})  # the model is never needed for advice
    crew.ensure_bots()
    return w, crew


def said(w, who="Rusty"):
    return " ".join(m["text"] for m in w.chat if m["sender"] == who)


def test_suggests_a_plan_and_does_it_after_yes():
    w, crew = setup()
    w.inventory.update({"Concrete": 0, "Limestone": 0})
    w.say("Steve", "Rusty, help me make 2 concrete")
    assert crew.poll() == []  # advice is not a job yet
    text = said(w)
    assert "short 2 Concrete" in text and "1) Hand-mine 6 Limestone" in text and "2) Hand-craft 2 Concrete" in text
    assert w.inventory["Concrete"] == 0  # nothing done before the player agrees
    w.say("Steve", "Rusty, do it")
    crew.poll()
    [r] = crew.run_pending()
    assert r.success and r.usage == {"advisor": 1} and w.inventory["Concrete"] == 2


def test_only_the_steps_the_player_picks_and_no_means_nothing():
    w, crew = setup()
    w.inventory.update({"Concrete": 0, "Limestone": 0})
    w.say("Steve", "Rusty, help me make 2 concrete")
    crew.poll()
    w.say("Steve", "Rusty, just 1")
    crew.poll()
    crew.run_pending()
    assert w.inventory["Limestone"] >= 6 and w.inventory["Concrete"] == 0  # mined, didn't craft
    w.say("Steve", "Rusty, help me make 2 concrete")
    crew.poll()
    w.say("Steve", "Rusty, no")
    crew.poll()
    assert crew.run_pending() == [] and "I'll leave that to you" in said(w)


def test_what_next_reads_the_to_do_list_and_says_what_it_cant_do_by_hand():
    w, crew = setup()
    w.say("Steve", "Rusty, what should I do next?")
    crew.poll()
    assert "To Do list: it's empty" in said(w)
    w.inventory.update({"Iron Ingot": 0, "Iron Plate": 0})
    plan = advisor.advise(crew._call, {"Iron Plate": 4}, "4 Iron Plate")
    assert plan.steps == [] and plan.notes == ["6 Iron Ingot from a Smelter (can't be made by hand)"]


def test_bot_lines_and_pop_up_echoes_are_never_orders():
    # Real log: a pop-up echo "Rusty: I can't build..." (sender Bot) came back to Rusty as a new order.
    w, crew = setup()
    before = said(w)
    w.say("Bot", "Rusty: I can't build the iron line", "custom")
    w.say("Sparky", "Rusty, build an iron line", "custom")
    assert crew.poll() == [] and said(w) == before


def test_collect_orders_run_right_away_without_the_model():
    # Real log: "rusty, collect resources from the miners" went to the model, which tried to build a line.
    w, crew = setup()
    node = min(w.nodes, key=lambda n: (n["x"] - w.player[0]) ** 2 + (n["y"] - w.player[1]) ** 2)
    w.portables.append({"resource": node["resource"], "x": node["x"], "y": node["y"], "holds": 30, "since": w.now()})
    w.say("Steve", "rusty, collect resources from the miners")
    crew.poll()
    [r] = crew.run_pending()
    assert r.success and r.usage == {"advisor": 1} and "Collected" in said(w)
    w.say("Steve", "rusty, collect all the neaby resrouces")  # Steve's spelling
    crew.poll()
    [r] = crew.run_pending()
    assert r.usage == {"advisor": 1} and "Hand-mine" in said(w)


def test_build_works_when_the_mod_has_no_area_claims():
    # Real log: every build failed with "site is taken: unknown tool: claim_area" (the real mod has no claims yet).
    from sfagent.macros import claim
    assert claim(lambda t, **a: {"error": "unknown tool: claim_area"}, x=0, y=0, radius_m=5, purpose="x") == (None, None)
    assert claim(lambda t, **a: {"error": "area held by Sparky"}, x=0, y=0, radius_m=5, purpose="x") == (None, "area held by Sparky")


def test_a_part_on_the_to_do_list_is_made_not_just_its_ingredients():
    # Playtest: "Iron Plate x1 run" on the list showed up as 3 Iron Ingot in totalCost, so plates were never crafted.
    w, crew = setup()
    w.inventory.update({"Iron Plate": 0, "Iron Ingot": 30})
    crew._call("todo", mode="ensure", items=[{"query": "Iron Plate", "amount": 4}])
    plan = advisor.advise(crew._call)
    assert plan.short.get("Iron Plate") == 4  # 4 plates asked = 2 recipe runs on the list = 4 plates
    assert any("Hand-craft" in s.text and "Iron Plate" in s.text for s in plan.steps)


def test_steves_first_messages_get_answers():
    # Real chat after a restart: none of these got a reply.
    w, crew = setup()
    for text in ("hi rusty", "rust?", "rust what should we do?"):
        before = len(said(w).split(" ")) if said(w) else 0
        w.say("Steve", text)
        crew.poll()
        assert said(w) and len(said(w).split(" ")) > before, text
    assert "Try:" in said(w) and "To Do list" in said(w)
