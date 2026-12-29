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


def test_rebuild_with_nothing_built_says_so(tmp_path):
    w, crew = setup(tmp_path)
    w.say("Steve", "Rusty, rebuild that line")
    crew.poll()
    assert "I only rebuild lines I built" in said(w)[-1]
