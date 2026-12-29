"""'Rusty, build storage containers and move everything into them' (Steve, Dec 29: his inventory was full)."""
from sfagent.crew import Crew
from sfagent.fakegame.world import FakeWorld
from sfagent.llm import ScriptedChat
from sfagent.mcp_client import InProcessTransport, McpServer, ToolRouter
from sfagent.storage import containers_needed


def setup():
    clock = {"t": 0.0}
    w = FakeWorld(clock=lambda: clock["t"])
    w.fair_play = True
    router = ToolRouter([McpServer("game", InProcessTransport(w)).connect()])
    crew = Crew(router, {"Rusty": ScriptedChat([])})  # no model needed
    crew.ensure_bots()
    return w, crew


def boxes(w):
    return [t for t in w.things if t.kind.storage]


def test_builds_enough_containers_and_empties_the_inventory():
    w, crew = setup()
    w.inventory.clear()
    w.inventory.update({f"Item {k}": 250 for k in range(15)})  # 15 kinds x 3 stacks = 45 slots: 2 containers
    w.inventory.update({"Iron Plate": 20, "Iron Rod": 20})     # what 2 containers cost in fair play
    w.say("Steve", "rusty build storage containers and move everything into those containers")
    crew.poll()
    [r] = crew.run_pending()
    text = " ".join(m["text"] for m in w.chat if m["sender"] == "Rusty")
    assert r.success and r.usage == {"advisor": 1}, text
    assert len(boxes(w)) == 2 and "Built 2 storage containers" in text
    assert not any(v > 0 for v in w.inventory.values()), w.inventory
    assert sum(sum(b.stored.values()) for b in boxes(w)) == 15 * 250


def test_stash_fills_matching_boxes_first_and_reports_what_did_not_fit():
    w, crew = setup()
    w.fair_play = False
    crew._call("build", query="Storage Container", x=20, y=0, z=10)
    [b] = boxes(w)
    b.stored["Screws"] = 50
    w.inventory.clear()
    w.inventory.update({"Screws": 100, **{f"Item {k}": 300 for k in range(5)}})
    r = crew._call("stash", near_x=20, near_y=0, near_z=10, radius_m=3)
    assert r["moved"]["Screws"] == 100 and b.stored["Screws"] == 150 and not r["left"]  # 17 of 24 slots
    w.inventory.update({f"More {k}": 300 for k in range(5)})  # 15 more stacks, 7 slots left
    r = crew._call("stash", near_x=20, near_y=0, near_z=10, radius_m=3)
    assert sum(r["left"].values()) == 800 and "full" in r["note"] and sum(w.inventory.values()) == 800
    assert containers_needed(0) == 1 and containers_needed(24) == 1 and containers_needed(25) == 2


def test_empty_containers_near_the_player_are_used_before_building_more():
    w, crew = setup()
    w.fair_play = False
    crew._call("build", query="Storage Container", x=15, y=0, z=10)
    w.inventory.clear()
    w.inventory.update({"Screws": 500, "Iron Rod": 300})
    w.say("Steve", "rusty, put everything in storage")
    crew.poll()
    [r] = crew.run_pending()
    text = " ".join(m["text"] for m in w.chat if m["sender"] == "Rusty")
    assert r.success and len(boxes(w)) == 1 and "Used 1 empty one already there" in text, text
    assert not any(w.inventory.values())


def test_collect_an_item_takes_it_from_the_containers_and_the_to_do_list_uses_them_first():
    # Real chat (Dec 29): "rusty collect wire" emptied the portable miners and hand-mined copper instead.
    w, crew = setup()
    w.fair_play = False
    crew._call("build", query="Storage Container", x=15, y=0, z=10)
    [b] = boxes(w)
    b.stored.update({"Wire": 248, "Iron Plate": 49})
    w.inventory.clear()
    w.say("Steve", "rusty collect wire")
    crew.poll()
    [r] = crew.run_pending()
    assert r.success and w.inventory.get("Wire") == 248 and b.stored["Wire"] == 0
    from sfagent import advisor
    plan = advisor.advise(crew._call, {"Iron Plate": 24})
    assert plan.steps[0].tool == "stash" and plan.steps[0].args["take"] == [{"item": "Iron Plate", "count": 24}]
    assert len(plan.steps) == 1  # nothing to craft: it's all in storage


def test_short_item_names_find_the_right_item():
    # Steve, Dec 29: "rusty can you collect 200 plates" collected ore from the portable miners instead.
    from sfagent.storage import TAKE_RE, match_item
    items = ["Iron Plate", "Reinforced Iron Plate", "Screws", "Iron Rod"]
    assert match_item("plates", items) == "Iron Plate"
    assert match_item("reinforced plates", items) == "Reinforced Iron Plate"
    assert match_item("rods", items) == "Iron Rod"
    assert match_item("from the miners", items) is None
    for t in ("collect 200 plates", "I need 200 plates", "can I have 200 plates", "give me 200 plates"):
        assert TAKE_RE.match(t).group(1) == "200"
