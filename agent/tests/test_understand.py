"""Known orders by the rules, everything else by one small AI call first (Dec 31)."""
import json

import pytest

from sfagent import understand
from sfagent.crew import Crew
from sfagent.llm import Reply, ScriptedChat
from tests.test_crew import setup


def crew_with(*answers):
    world, router = setup()
    said, prompts, left = [], [], list(answers)
    def policy(messages):
        prompts.append(messages)
        a = left.pop(0)
        return Reply(content=a if isinstance(a, str) else json.dumps(a))
    c = Crew(router, {"Rusty": ScriptedChat(policy)}, on_event=lambda e: said.append(e["text"]) if e.get("event") == "chat" else None)
    c.ensure_bots()
    return c, said, prompts


def tell(c, text, i=1):
    return c.handle({"id": i, "sender": "Steve", "type": "player", "text": f"Rusty, {text}"})


def test_unsure():
    for t in ("why did you upgrade the belts?", "don't rebuild the screw line", "clean out all of the containers",
              "upgrade the belts but not the lifts", "build a wire line and then a cable line", "which belts are too slow"):
        assert understand.unsure(t), t


@pytest.mark.parametrize("order", [o for o, _ in understand.KNOWN])
def test_every_known_order_is_taken_by_the_rules(order, monkeypatch):
    assert not understand.unsure(order)
    c, said, prompts = crew_with()
    jobs = []
    monkeypatch.setattr(c, "_assign", jobs.append)
    real = c._call  # the pretend game has no milestones tool
    monkeypatch.setattr(c, "_call", lambda n, **a: {"milestones": [{"name": "Advanced Steel Production", "tier": 4, "done": False, "cost": []}]}
                        if n == "milestones" else real(n, **a))
    before = len(said)
    c.handle({"id": 1, "sender": "Steve", "text": f"Rusty, {order}", "known": True})
    plain = [j for j in jobs if not (j.steps or j.line or "slab" in j.text)]
    assert not plain and (jobs or len(said) > before) and not prompts, order


def test_a_known_order_costs_no_ai():
    c, said, prompts = crew_with()
    assert tell(c, "build an iron ingot line").line and not prompts


def test_unclear_words_become_a_known_order():
    c, said, prompts = crew_with({"order": "slab mode 1"})
    tell(c, "could you give me some flat floor to build on")
    c.run_pending()
    assert len(prompts) == 1 and any("Slab mode done" in s for s in said)
    assert "could you give me some flat floor" in prompts[0][1]["content"]


def test_a_guess_that_takes_things_down_waits_for_a_yes():
    c, said, prompts = crew_with({"order": "dismantle everything"}, {"say": "OK."})
    tell(c, "I'm sick of this mess, start fresh")
    c.run_pending()
    assert "Do you mean" in said[-1] and c.meant and not c.pending
    tell(c, "yes")
    assert "Rusty" in c.pending  # the plan, which itself waits for "do it"
    c, said, prompts = crew_with({"order": "dismantle everything"})
    tell(c, "I'm sick of this mess, start fresh")
    c.run_pending()
    tell(c, "no")
    assert not c.meant and not c.pending and "Rusty" in c.asked


def test_a_question_then_the_answer_goes_back_with_the_chat():
    c, said, prompts = crew_with({"ask": "Rods or plates?"}, {"order": "slab mode 1"})
    tell(c, "make more of that stuff")
    c.run_pending()
    assert said[-1] == "Rods or plates?"
    tell(c, "rods")
    c.run_pending()
    assert "Rods or plates?" in prompts[1][1]["content"] and "The message: rods" in prompts[1][1]["content"]


def test_a_teardown_nothing_matches_never_goes_step_by_step():
    c, said, prompts = crew_with({"order": "tear down the cable line"})
    tell(c, "get rid of the cable thing")
    c.run_pending()
    tell(c, "yes")
    c.run_pending()
    assert len(prompts) == 1 and "leaving everything standing" in said[-1]


def test_a_failed_job_gets_a_second_look(monkeypatch):
    from sfagent import upgrade
    c, said, prompts = crew_with({"say": "The parts ran out.", "order": "collect 200 wire"})
    def boom(*a, **k):
        return {"error": "ran out of Steel Beam"}
    monkeypatch.setattr(upgrade, "run", boom)
    tell(c, "upgrade the belts here")
    c.run_pending()
    assert "ran out of Steel Beam" in prompts[0][1]["content"] and said[-1].startswith("The parts ran out.") and c.meant


def test_nonsense_from_the_ai_falls_back_to_step_by_step():
    from sfagent.llm import ToolCall
    world, router = setup()
    n = []
    def policy(messages):
        n.append(1)
        return Reply(content="hmm") if len(n) == 1 else Reply(tool_calls=[ToolCall("1", "finish", {"success": True, "summary": "Did it."})])
    c = Crew(router, {"Rusty": ScriptedChat(policy)})
    c.ensure_bots()
    tell(c, "do a little dance")
    c.run_pending()
    assert len(n) == 2
