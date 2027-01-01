"""Steve, Dec 31: Rusty misread orders and ran them. Every job is checked against the words and read back first."""
import pytest

from sfagent import advisor, gate, goals, tidy
from sfagent.crew import Order
from tests.test_understand import crew_with, tell

COST = [{"item": "Automated Wiring", "need": 100, "paid": 0}, {"item": "Smart Plating", "need": 1000, "paid": 1000}]


@pytest.fixture(autouse=True)
def own_setting(monkeypatch, tmp_path):
    monkeypatch.setattr(gate, "SETTING", tmp_path / "confirm.json")


def crew(monkeypatch=None, *answers, progress=None):
    """A crew that asks first, in the pretend game; `calls` are the game tools it used."""
    c, said, prompts = crew_with(*answers)
    c.confirm, calls, real = True, [], c.router.call
    def call(name, args=None):
        calls.append(name)
        return real(name, args or {})
    c.router.call = call
    if progress:
        inner = c._call
        c._call = lambda n, **a: {"elevator": {"cost": progress}} if n == "get_progress" else inner(n, **a)
    return c, said, prompts, calls


def bare(c, text, sender="Steve"):
    return c.handle({"id": 9, "sender": sender, "type": "player", "text": text})


def started(c):
    return [o for w in c.workers.values() for o in list(w.jobs.queue)]


def test_transfer_to_the_elevator_never_builds_and_offers_the_hand_over():
    c, said, prompts, calls = crew(progress=COST)
    tell(c, "transfer the automated wiring to the space elevator")
    assert said[-1].startswith("Put Automated Wiring in the Space Elevator (up to 100 Automated Wiring). Go?")
    assert not started(c) and not prompts and not {"build", "build_belt", "build_many"} & set(calls)
    tell(c, "yes")
    assert [s.tool for s in started(c)[0].steps] == ["elevator_pay"]


def test_a_build_matched_to_a_transfer_is_refused_whatever_rule_matched_it():
    c, said, *_ = crew()
    c.words["Rusty"] = "transfer the automated wiring to the platform"
    c._assign(Order("Rusty", "build an Assembler making Smart Plating", "Steve", 1,
                    steps=[advisor.Step("x", "elevator_cell", {"product": "Smart Plating"})]))
    assert "You asked me to move Automated Wiring" in said[-1] and "did nothing" in said[-1] and not started(c) and not c.waiting


def test_reinforced_iron_plate_line_is_read_back_by_its_name():
    c, said, *_ = crew()
    tell(c, "make a reinforced iron plate line")
    assert "Reinforced Iron Plate" in said[-1] and "Go?" in said[-1] and not started(c)


def test_another_part_than_the_one_named_is_refused():
    c, said, *_ = crew()
    c.words["Rusty"] = "make a reinforced iron plate line"
    c._assign(Order("Rusty", "x", "Steve", 1, line={"product": "Iron Plate"}))
    assert "You said Reinforced Iron Plate" in said[-1] and "Iron Plate" in said[-1] and not started(c)


def test_a_wrong_rewording_by_the_ai_is_caught():
    c, said, prompts, _ = crew(None, {"order": "build an iron plate line"})
    tell(c, "could you not forget that we wanted rotors going")
    c.run_pending()
    assert len(prompts) == 1 and "You said Rotor" in said[-1] and not started(c) and not c.waiting


@pytest.mark.parametrize("text, line", [("build an iron rod line", "Iron Rod"), ("build a screw line", "Screw"), ("make a plate line", "Iron Plate")])
def test_orders_that_fit_still_go_through(text, line):
    c, said, *_ = crew()
    tell(c, text)
    assert "Go?" in said[-1]
    tell(c, "do it")
    assert started(c)[0].line["product"] == line


def test_no_and_anything_else_drop_it():
    c, said, *_ = crew()
    tell(c, "build an iron rod line")
    tell(c, "no")
    assert "I won't" in said[-1] and not c.waiting
    tell(c, "build an iron rod line")
    tell(c, "build a screw line")
    assert "Screws" in said[-1]
    tell(c, "yes")
    assert [o.line["product"] for o in started(c)] == ["Screw"]


def test_fetching_to_the_inventory_is_not_asked_about():
    order = Order("Rusty", "x", "S", 1, steps=[advisor.Step("x", "bring_items", {"items": {"Wire": 5}})])
    assert not gate.needs_yes(order)


def test_yes_to_an_a_or_b_question_is_asked_again():
    for q, one in (("1) the last line I built 2) every line here. Say 1 or 2.", "the last line I built"), ("Rods or plates?", "Rods")):
        c, said, prompts, _ = crew(None, {"ask": q}, {"say": "OK."})
        tell(c, "do that thing with the stuff")
        c.run_pending()
        tell(c, "yes")
        assert said[-1].startswith(f"Which one: 1) {one} or 2) ") and not started(c) and len(prompts) == 1
        bare(c, "1")
        c.run_pending()
        assert f"The message: {one}" in prompts[1][1]["content"]


def test_choices():
    assert gate.choices("What should I take down? 1) The last line I built 2) A line you name 3) Everything on the map. Say 1, 2 or 3.") \
        == ["The last line I built", "A line you name", "Everything on the map"]
    assert gate.choices("Do you want rods or plates?") == ["rods", "plates"]
    assert gate.choices("Should I build it here?") == [] and gate.choices("Do you want walls or not?") == []
    assert gate.option("the second one", ["rods", "plates"]) == "plates" and gate.option("plates", ["rods", "iron plates"]) == "iron plates"
    assert gate.option("a", ["rods", "plates"]) is None


FOUND = [{"class": "Build_AssemblerMk1_C", "x": -1714, "y": -350, "z": -7}, *({"class": "Build_StorageContainerMk1_C", "x": -1115, "y": -1250, "z": z} for z in (26, 30)),
         {"class": "Build_StorageContainerMk1_C", "x": -1714, "y": -335, "z": -6}]


def test_clean_up_is_a_numbered_list_and_takes_nothing_down(monkeypatch):
    monkeypatch.setattr(tidy, "idle", lambda call: FOUND)
    c, said, _, calls = crew()
    tell(c, "clean up non-essential")
    assert "1) Assembler at (-1714, -350): no belt on it; 2) 2 empty boxes at (-1115, -1250); 3) 1 empty box at (-1714, -335)" in said[-1]
    assert "dismantle" not in calls and not started(c)
    bare(c, "1 3")
    (step,) = started(c)[0].steps  # the picked ones as one job
    assert step.tool == "clean_up" and [s["y"] for s in step.args["spots"]] == [-350, -335]


def test_answers_need_no_name_while_the_question_is_open(monkeypatch):
    c, said, *_ = crew()
    n = len(said)
    for t in ("yes", "1", "do it"):
        assert bare(c, t) is None
    assert len(said) == n and not started(c)  # nothing was asked
    tell(c, "build an iron rod line")
    n = len(said)
    for t in ("nice day", "1 more minute", "yes I saw that film"):
        bare(c, t)  # ordinary chat
    bare(c, "yes", sender="Someone else")
    assert len(said) == n and "Rusty" in c.waiting
    bare(c, "Yes!")
    assert len(started(c)) == 1
    bare(c, "yes")
    assert len(started(c)) == 1  # answered already


def test_an_old_question_is_not_answered_by_a_bare_yes(monkeypatch):
    from sfagent import crew as crew_mod
    c, *_ = crew()
    tell(c, "build an iron rod line")
    monkeypatch.setattr(crew_mod, "OPEN_S", -1.0)
    bare(c, "yes")
    assert not started(c)
    tell(c, "yes")  # with the name it still counts
    assert started(c)


def test_step_by_step_work_is_read_back_too():
    c, said, prompts, _ = crew(None, {"free": "Put a lookout tower on the hill"})
    tell(c, "I fancy a nice view from up there")
    c.run_pending()
    assert "step by step: Put a lookout tower on the hill. Go?" in said[-1] and len(prompts) == 1 and not started(c)
    bare(c, "go")
    assert started(c)[0].agreed


def test_stop_asking_and_ask_me_first():
    c, said, *_ = crew()
    tell(c, "stop asking")
    assert not c.confirm and gate.load() is False
    tell(c, "build an iron rod line")
    assert started(c)
    tell(c, "ask me first")
    assert c.confirm and gate.load() is True
    gate.SETTING.unlink()
    assert gate.load() is True  # on unless turned off


def test_reconfigure_all_factories_is_a_list(monkeypatch):
    plan = advisor.Plan("the factory check", steps=[advisor.Step("take down 2 empty boxes at (1, 2)", "clean_up", {"spots": FOUND[1:3]})])
    monkeypatch.setattr(goals, "review", lambda call: (["Rotor: 0 of 2 machines working."], plan))
    c, said, prompts, _ = crew()
    tell(c, "reconfigure all factories")
    assert said[-2].startswith("Rotor: 0 of 2") and "1) take down 2 empty boxes at (1, 2)" in said[-1] and not started(c) and not prompts


def test_a_named_line_is_never_swapped_for_the_nearest_one(monkeypatch, tmp_path):
    from sfagent import crew as crew_mod
    from sfagent.lines import LineBook
    c, said, *_ = crew()
    c.lines = LineBook(tmp_path)
    plate = {"id": 1, "product": "Iron Plate", "node": {"x": 0, "y": 0}, "pieces": [{"x": i, "y": 0, "z": 0} for i in range(10)]}
    monkeypatch.setattr(c.lines, "all", lambda: [plate])
    monkeypatch.setattr(crew_mod, "built_onto", lambda call, line: False)
    monkeypatch.setattr(crew_mod, "still_there", lambda call, line: plate["pieces"])
    for t in ("tear down the screw line", "tear down the rotor line"):
        tell(c, t)
        assert not c.pending and ("no Screw line" in said[-1] or "no rotor line" in said[-1])
    tell(c, "tear down the plate line")
    assert "Iron Plate line" in said[-1] and c.pending
    c.pending.clear()
    monkeypatch.setattr(crew_mod, "still_there", lambda call, line: plate["pieces"][:1])  # only its Miner, under a new tower
    tell(c, "tear down the plate line")
    assert "already gone" in said[-1] and not c.pending


def test_nothing_to_do_is_said_not_asked():
    c, said, *_ = crew(progress=COST)
    tell(c, "make smart plating for the space elevator")
    assert "doesn't take any more Smart Plating" in said[-1] and "Go?" not in said[-1] and not c.waiting
