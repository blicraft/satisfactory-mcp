"""The playtest plays the player's side in the pretend game: everything should come out clean there."""
from sfagent.fakegame.world import FakeWorld
from sfagent.mcp_client import InProcessTransport, McpServer, ToolRouter
from sfagent.playtest import Playtest
import json


def test_playtest_runs_clean_in_the_pretend_game(tmp_path):
    w = FakeWorld(clock=lambda: 0.0)
    w.fair_play = True
    router = ToolRouter([McpServer("game", InProcessTransport(w)).connect()])
    call = lambda t, **a: json.loads(router.call(t, a).text)
    r = Playtest(router, call, tmp_path, settle=w.advance).run()
    assert r["ok"], "\n".join(r["findings"] + r["log"])
    assert any("Rebuilt: took down" in line for line in r["log"])


def test_playtest_reports_a_reply_loop(tmp_path):
    w = FakeWorld(clock=lambda: 0.0)
    router = ToolRouter([McpServer("game", InProcessTransport(w)).connect()])
    call = lambda t, **a: json.loads(router.call(t, a).text)
    pt = Playtest(router, call, tmp_path, settle=w.advance)
    pt.crew.say("Rusty", "x")  # make the next order look chatty
    pt.replies += ["same"] * 7
    pt.crew.handle = lambda m: pt.replies.extend(["same"] * 7)
    pt.order("Rusty, status")
    assert any("replies" in f for f in pt.findings) and any("twice" in f for f in pt.findings)


def test_playtest_a_screw_line(tmp_path):
    w = FakeWorld(clock=lambda: 0.0)
    w.fair_play = True
    router = ToolRouter([McpServer("game", InProcessTransport(w)).connect()])
    call = lambda t, **a: json.loads(router.call(t, a).text)
    r = Playtest(router, call, tmp_path, settle=w.advance, product="screw").run()
    assert r["ok"], "\n".join(r["findings"] + r["log"])
    assert any("Screw line" in line and "120/min" in line for line in r["log"])
