"""Steve's orders of Dec 31 that Rusty couldn't do."""
from types import SimpleNamespace as NS

from sfagent import crew, goals, supply

MS = {"milestones": [{"name": "Advanced Steel Production", "done": False, "cost": [{"item": "Rotor", "need": 200, "paid": 0}]},
                     {"name": "Logistics Mk.3", "done": False, "cost": []}]}


def order(said):
    got, says = [], []
    me = NS(_call=lambda n, **a: MS if n == "milestones" else {}, say=lambda b, t: says.append(t), _assign=got.append, pending={})
    crew.Crew._advice(me, "Rusty", said, {"sender": "Steve", "id": 1})
    return (got[0].steps[0].tool, got[0].steps[0].args) if got else says


def test_his_own_words(monkeypatch):
    assert order("I need all the resources for the current milestone in my inventory") == ("milestone_parts", {"name": ""})
    assert order("get me the parts for Advanced Steel Production") == ("milestone_parts", {"name": "Advanced Steel Production"})
    assert order("I have plenty of versatile framework time to start rebuilding our factories to get ready to produce automated wiring")[0] == "start_wiring"
    monkeypatch.setattr(goals, "power_text", lambda c: "power")
    assert order("expand the coal power plants to meet the need") == ["power"]
    assert order("how's the milestone going?") == ["No milestone is selected at the HUB right now."]


def test_parts_are_what_he_lacks_and_may_use_the_reserve(monkeypatch):
    asked = []
    monkeypatch.setattr(supply, "fetch", lambda c, want, at, reserve=True: asked.append((want, reserve)) or {"Rotor": 100})
    r = goals.fetch_parts(lambda n, **a: MS if n == "milestones" else {"inventory": {"Rotor": 40}}, "Advanced Steel Production")
    assert asked == [({"Rotor": 160}, False)] and r["short"] == {"Rotor": 60}


def test_wiring_waits_for_the_unlock():
    assert "still locked" in goals.wiring(lambda n, **a: {"error": "product not in machine recipes"})["report"]
    done = []
    assert "can't make any" in goals.wiring(lambda n, **a: (done.append(a["product"]) if n == "set_recipe" else None) or {})["error"]
    assert done == ["Stator", "Automated Wiring"]
