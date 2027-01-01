"""Elevator phase 3 (Dec 31): the plan, and the two towers it builds from storage."""
import pytest

from sfagent import boxfed, goals

COST = [{"item": "Versatile Framework", "need": 2500, "paid": 0}, {"item": "Modular Engine", "need": 500, "paid": 0}]


def game(cost=COST, frames=700, motors=False, done=False):
    nodes = [{"storage": True, "makes": {}, "x": 0, "y": 0, "z": 0}] + ([{"makes": {"Motor": 2.5}, "x": 1, "y": 1, "z": 1}] if motors else [])
    def call(tool, **a):
        return {"get_progress": {"elevator": {"cost": cost}}, "conveyor_network": {"nodes": nodes, "links": []},
                "milestones": {"milestones": [{"name": "Oil Processing", "done": done, "cost": [{"item": "Motor", "need": 50, "paid": 0}]},
                                              {"name": "Industrial Manufacturing", "done": done, "cost": []}]},
                "list_storages": {"storages": [{"x": 0, "y": 0, "z": 0, "items": [{"item": "Modular Frame", "count": frames}, {"item": "Versatile Framework", "count": 900}]}]}}[tool]
    return call


def test_plan_names_the_frames_the_motors_and_the_milestone():
    lines, plan = goals.phase(game())
    text = " ".join(lines)
    assert "900 of 2500" in text and "1000 Motor, 7500 Rubber, 1000 Smart Plating" in text and "Pick Oil Processing" in text and "800 more Modular Frames" in text
    assert [s.args["product"] for s in plan.steps] == [boxfed.MF_RIP, "Motor"]
    assert all(s.args["product"] == s.args["product"].title() for s in plan.steps)  # build_factory title-cases it


def test_nothing_to_build_when_it_is_all_there():
    assert goals.phase(game(frames=5000, motors=True))[1] is None
    assert "paid in full" in goals.phase(game(cost=[]))[0][0]


@pytest.mark.parametrize("text, hit", [("help build the next phase of the factories", True), ("what do we need for the next phase?", True),
                                       ("build the next floor", False), ("send the phase", False)])
def test_words(text, hit):
    assert bool(goals.PHASE_RE.search(text)) == hit


def test_amounts():
    n, fill = boxfed.amounts("Motor", {"Steel Pipe": 3300, "Wire": 54000, "Rotor": 2300}, 1)
    assert n == 350 and fill == {"Steel Pipe": 2100, "Wire": 5600, "Rotor": 700}
    n, fill = boxfed.amounts(boxfed.MF_RIP, {boxfed.RIP: 5771, "Iron Rod": 14666}, 3)
    assert n == 500 and fill == {boxfed.RIP: 750, "Iron Rod": 3000}
    assert boxfed.product_of("build a motor tower from the depot") == "Motor"
    assert boxfed.product_of("build a modular frame tower from the reinforced plates in storage") == boxfed.MF_RIP
    assert boxfed.product_of("build a modular frame tower from the depot") == "Modular Frame"
