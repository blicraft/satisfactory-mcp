"""Rebuilding: a bot keeps the lines it built and can take one down (refund to the player) and build it again."""
import math

from sfagent.crew import Crew
from sfagent.fakegame.world import FakeWorld
from sfagent.lines import LineBook
from sfagent.llm import ScriptedChat
from sfagent.mcp_client import InProcessTransport, McpServer, ToolRouter


def setup(tmp_path):
    clock = {"t": 0.0}
    w = FakeWorld(clock=lambda: clock["t"])
    w.fair_play = True
    router = ToolRouter([McpServer("game", InProcessTransport(w)).connect()])
    crew = Crew(router, {"Rusty": ScriptedChat([])}, lines=LineBook(tmp_path))  # no model needed
    crew.ensure_bots()
    return w, crew


def said(w):
    return [m["text"] for m in w.chat if m["sender"] == "Rusty"]


def test_build_a_line_by_chat_needs_no_model_and_is_remembered(tmp_path):
    w, crew = setup(tmp_path)
    w.say("Steve", "Rusty, build an iron ingot line")
    crew.poll()
    [r] = crew.run_pending()
    assert r.success and r.usage == {"line": 1}, r
    [line] = crew.lines.all()
    assert line["product"] == "Iron Ingot" and any("Miner" in p["cls"] for p in line["pieces"])


def test_rebuild_suggests_first_then_takes_down_only_its_own_pieces_and_builds_again(tmp_path):
    w, crew = setup(tmp_path)
    mine = [t for t in w.things]  # what the player had before (generator etc.)
    w.say("Steve", "Rusty, build an iron ingot line")
    crew.poll()
    crew.run_pending()
    node = crew.lines.all()[0]["node"]
    old = {t.id for t in w.things if t not in mine and math.dist(t.pos[:2], (node["x"], node["y"])) <= 50}
    w.say("Steve", "Rusty, rebuild that line")
    crew.poll()
    assert crew.run_pending() == [] and "Take down the Iron Ingot line" in said(w)[-1]  # nothing done yet
    w.say("Steve", "Rusty, do it")
    crew.poll()
    [r] = crew.run_pending()
    assert r.success and any(t.startswith("Rebuilt: took down") for t in said(w)), said(w)
    now = {t.id for t in w.things}
    assert old and not (old & now) and all(t in w.things for t in mine)  # its old line gone, none of the player's things
    # (its power run out to the generator stays and feeds the new line)
    [line] = crew.lines.all()
    assert {p["cls"] for p in line["pieces"]} >= {"Build_MinerMk1_C", "Build_SmelterMk1_C"}


def test_rebuild_with_nothing_of_mine_near_means_the_line_by_the_player_as_a_tower(tmp_path):
    # Dec 30: "rusty rebuild this line" by the HUB rebuilt Rusty's last line 950 m away instead, twice.
    w, crew = setup(tmp_path)
    w.say("Steve", "Rusty, rebuild that line")
    crew.poll()
    crew.run_pending()
    assert any("tower" in t for t in said(w)), said(w)


def test_do_it_with_no_plan_waiting_does_not_guess(tmp_path):
    # Real chat: after a restart "rusty do it" went to the model, which guessed (it built a line).
    w, crew = setup(tmp_path)
    w.say("Steve", "rusty do it")
    assert crew.poll() == [] and "I don't have a plan waiting" in said(w)[-1]


def test_rebuild_refuses_a_line_that_no_longer_matches(tmp_path):
    # Real chat: the save came back from an older one, and a rebuild took a different line half apart.
    w, crew = setup(tmp_path)
    w.say("Steve", "Rusty, build an iron ingot line")
    crew.poll()
    crew.run_pending()
    line = crew.lines.all()[0]
    smelter = next(p for p in line["pieces"] if "Smelter" in p["cls"])
    crew._call("dismantle", x=smelter["x"], y=smelter["y"], z=smelter["z"], radius_m=1.5, name="Smelter")
    count = len(w.things)
    w.say("Steve", "Rusty, rebuild that line")
    crew.poll()
    assert "won't take it apart" in said(w)[-1] and crew.run_pending() == [] and len(w.things) == count


def test_the_line_list_does_not_break_saved_patterns(tmp_path):
    # Real chat: every model order failed with "list indices must be integers or slices, not str":
    # lines.json sits in the patterns folder and was read as a pattern.
    from sfagent.patterns import PatternLibrary
    LineBook(tmp_path).add({"product": "Iron Ingot", "node": {"x": 0, "y": 0, "z": 0}, "machines": 1,
                            "pieces": [{"cls": "Build_MinerMk1_C", "x": 0, "y": 0, "z": 0}]})
    lib = PatternLibrary(tmp_path)
    assert lib.list() == [] and lib.get("lines") is None


def test_rebuild_means_the_latest_line_and_never_one_the_player_built_onto(tmp_path):
    # Overnight: "rebuild that line" picked the nearest line Rusty had built, which Steve had extended into his
    # screw line (its container fed his rod constructor), and took 7 of its pieces down.
    w, crew = setup(tmp_path)
    w.say("Steve", "Rusty, build an iron ingot line")
    crew.poll()
    crew.run_pending()
    first = crew.lines.all()[0]
    w.say("Steve", "Rusty, build a copper ingot line")
    crew.poll()
    crew.run_pending()
    w.say("Steve", "Rusty, rebuild that line")
    crew.poll()
    assert "Copper Ingot" in said(w)[-1]  # the latest, not the nearest
    crew.pending.clear()
    from sfagent import lines as lines_mod
    orig = lines_mod.built_onto
    import sfagent.crew as crew_mod
    crew_mod.built_onto = lambda call, line: line["id"] == first["id"]
    try:
        w.say("Steve", "Rusty, rebuild the iron line")
        crew.poll()
        assert "built onto" in said(w)[-1] and crew.run_pending() == []
    finally:
        crew_mod.built_onto = orig
