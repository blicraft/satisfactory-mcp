"""Steve's chat of Dec 31 that Rusty got wrong."""
import re

import pytest

from sfagent import ask, assembly, goals


class Game:
    def __init__(self, room=10**6):
        self.room, self.inv = room, {}
        self.boxes = {(0, 0, 0): {"Automated Wiring": 120, "Concrete": 8251}, (900, 0, 0): {"Encased Industrial Beam": 135},
                      (5, 5, 0): {"Concrete": 400}, (-1110, -476, 236): {}, (-1110, -476, 248): {}, (40, 0, 0): {"Wire": 5000, "Cable": 2300}}
        self.nodes = [dict({"class": "Storage", "storage": True, "makes": {}, "takes": {}}, x=x, y=y, z=z) for x, y, z in self.boxes]
        self.nodes.append({"class": "Asm", "x": 9, "y": 9, "z": 0, "makes": {"Automated Wiring": 2.5}, "takes": {"Cable": 50}})
        self.links = [{"from": 2, "to": 6}, {"from": 4, "to": 6}]
        self.set = []

    def __call__(self, tool, **a):
        near = lambda r: [k for k in self.boxes if max(abs(k[0] - a["near_x"]), abs(k[1] - a["near_y"]), abs(k[2] - a["near_z"])) <= r]
        if tool == "conveyor_network":
            return {"nodes": self.nodes, "links": self.links}
        if tool == "list_storages":
            return {"storages": [{"x": k[0], "y": k[1], "z": k[2], "items": [{"item": i, "count": n} for i, n in v.items() if n]} for k, v in self.boxes.items()
                                 if max(abs(k[0] - a["near_x"]), abs(k[1] - a["near_y"])) <= a.get("radius_m", 1e9)]}
        if tool == "get_player_state":
            return {"positionMeters": {"x": 5000, "y": 0, "z": 0}}
        if tool == "get_player_inventory":
            return {"items": [{"item": i, "count": n} for i, n in self.inv.items() if n]}
        if tool == "get_machine_status":
            fed = [n for n in self.nodes for ln in self.links if n is self.nodes[ln["from"]] and n["x"] == a["near_x"] and n["y"] == a["near_y"]]
            return {"machines": [{"producing": False, "connections": [{"dir": "out", "connected": bool(fed)}]}]}
        if tool == "set_recipe":
            self.set.append(a["product"])
            return {}
        if tool == "stash":
            [k] = near(a["radius_m"])
            if "take" in a:
                t = a["take"][0]
                n = min(t["count"], self.boxes[k].get(t["item"], 0), self.room)
                self.boxes[k][t["item"]] = self.boxes[k].get(t["item"], 0) - n
                self.inv[t["item"]] = self.inv.get(t["item"], 0) + n
                return {"taken": {t["item"]: n}}
            moved = {i: n for i, n in self.inv.items() if i not in a["keep"] and n}
            for i, n in moved.items():
                self.boxes[k][i] = self.boxes[k].get(i, 0) + n
                self.inv[i] = 0
            return {"moved": moved}
        return {}


@pytest.mark.parametrize("text, items", [
    ("give me all that automated wiring", {"Automated Wiring": 120}),
    ("I need 500 concrete", {"Concrete": 500}),
    ("i need 10 encased industrial beams", {"Encased Industrial Beam": 10}),
    ("get me 20 of the encased beams", {"Encased Industrial Beam": 20}),
    ("I need 9000 concrete", None),          # not that much there: may mean building
    ("I need automated wiring", None),       # starts tower 2
    ("give me a screw line", None),
    ("collect resources from the miners", None)])
def test_want(text, items):
    assert ask.want(Game(), text) == items


def test_bring_from_anywhere_but_not_from_a_box_that_feeds_a_machine():
    g = Game()
    r = ask.bring(g, {"Concrete": 8600})
    assert g.inv["Concrete"] == 8251 and g.boxes[(5, 5, 0)]["Concrete"] == 400
    assert "8251 Concrete" in r["report"] and "don't hold any more" in r["report"]


def test_a_full_inventory_is_said():
    r = ask.bring(Game(room=0), {"Automated Wiring": 120})
    assert "your inventory is full" in r["error"] and "120 Automated Wiring" in r["error"]


def test_line_and_stock_questions():
    g = Game()
    t = ask.answer(g, "hows the automated wiring line going?")
    assert "0 of 1 machine working" in t and "(-1110, -476) is empty" in t and "120 in the containers" in t
    assert "8251 Concrete" in ask.answer(g, "how much concrete do we have?")
    assert "no rotors" in ask.answer(g, "how many rotors do we have")
    for other in ("how's the milestone going?", "how many trains does it take", "why is the wire line slow"):
        assert ask.answer(g, other) is None, other


def test_starting_the_wiring_fills_its_empty_boxes_and_never_claims_it_runs_dry():
    g = Game()
    g.inv["Wire"] = 57
    r = goals.wiring(g)
    assert g.set == ["Stator", "Automated Wiring"] and "800 Wire and 2000 Cable" in r["report"], r
    assert g.boxes[(-1110, -476, 248)]["Cable"] == 2000 and g.inv["Wire"] == 57
    r = goals.wiring(Game(room=0))
    assert "can't make any" in r["error"]


class Elevator(Game):
    def __init__(self, paid=0, tool=True):
        super().__init__()
        self.paid, self.tool = paid, tool

    def __call__(self, tool, **a):
        if tool == "get_progress":
            return {"elevator": {"cost": [{"item": "Smart Plating", "need": 1000, "paid": 1000}, {"item": "Automated Wiring", "need": 100, "paid": self.paid}]}}
        if tool == "elevator_pay":
            if not self.tool:
                return {"error": "unknown tool"}
            n = min(100 - self.paid, self.inv.get("Automated Wiring", 0))
            self.paid += n
            self.inv["Automated Wiring"] -= n
            return {"paid": {"Automated Wiring": n}, "ready": self.paid == 100}
        assert tool not in ("build", "build_belt")
        return super().__call__(tool, **a)


@pytest.mark.parametrize("text, want", [
    ("transfer the automated wiring to the space elevator", {"item": "Automated Wiring"}),
    ("put 100 automated wiring in the elevator", {"item": "Automated Wiring", "count": 100}),
    ("load the space elevator with smart plating", {"item": "Smart Plating"}),
    ("put everything in the space elevator", {"item": ""}),
    ("give the space elevator what it needs", {"item": ""}),
    ("make smart plating for the space elevator", None),
    ("shut the factories down once 1000 smart plating are in the space elevator", None),
    ("put everything in storage", None)])
def test_deliver(text, want):
    assert ask.deliver(Elevator(), text) == want
    assert bool(assembly.ELEVATOR_RE.search(text)) == text.startswith("make")


def test_deliver_an_item_the_elevator_does_not_take():
    assert "doesn't take concrete" in ask.deliver(Elevator(), "put the concrete in the space elevator")["error"]


def test_pay_takes_the_rest_from_containers():
    g = Elevator(paid=40)
    g.inv = {"Automated Wiring": 10}
    r = ask.pay(g, "Automated Wiring")
    assert g.paid == 100 and g.boxes[(0, 0, 0)]["Automated Wiring"] == 70 and "The phase is full" in r["report"]
    assert "put nothing in" in ask.pay(g, "Automated Wiring")["report"]


def test_pay_without_the_mod_tool_says_what_to_do():
    assert "drop it in" in ask.pay(Elevator(tool=False), "")["error"]


def test_no_smart_plating_cell_when_the_phase_has_enough():
    assert "built nothing" in assembly.elevator_cell(Elevator(), "Smart Plating")["error"]


class Cell(Game):
    """An Assembler at (0, 500) with two input boxes and an output box, and a depot box; the player carries 5 Rotors."""
    def __init__(self, fed=False):
        super().__init__()
        self.links, self.fed, self.gone = [], fed, []
        self.boxes = {(0, 0, 0): {"Rotor": 50}, (-3, 485, 0): {"Reinforced Iron Plate": 297}, (3, 485, 0): {"Rotor": 121}, (0, 530, 0): {}}
        self.inv = {"Rotor": 5}

    def __call__(self, tool, **a):
        if tool == "get_machine_status":
            out = []
            if abs(a["near_y"] - 500) <= a["radius_m"]:
                peer = lambda x, y: {"class": "Build_StorageContainerMk1_C", "x": x, "y": y, "z": 0, "belts": 1}
                out.append({"class": "Build_AssemblerMk1_C", "x": 0, "y": 500, "z": 0, "recipeProducts": [{"item": "Smart Plating"}], "connections": [
                    {"dir": "in", "cx": -2, "cy": 494, "cz": 1, "connected": True, "peer": peer(-3, 485)},
                    {"dir": "in", "cx": 2, "cy": 494, "cz": 1, "connected": True, "peer": peer(3, 485)},
                    {"dir": "out", "cx": 0, "cy": 505, "cz": 1, "connected": True, "peer": peer(0, 530)}]})
            for x, y, z in self.boxes:
                if max(abs(x - a["near_x"]), abs(y - a["near_y"])) <= a["radius_m"]:
                    out.append({"class": "Build_StorageContainerMk1_C", "x": x, "y": y, "z": z, "connections": [
                        {"dir": "in", "cx": x, "cy": y - 4, "cz": 1, "connected": y == 530 or self.fed},
                        {"dir": "out", "cx": x, "cy": y + 4, "cz": 1, "connected": y == 485}]})
            return {"machines": out}
        if tool == "dismantle":
            self.gone.append((a["name"], a["x"], a["y"]))
            self.inv["Cable"] = self.inv.get("Cable", 0) + 1
            return {}
        return super().__call__(tool, **a)


def test_remove_cell_puts_it_all_away_and_leaves_the_player_their_own():
    g = Cell()
    r = assembly.remove_cell(g, 0, 500, 0)
    assert {k: v for k, v in g.inv.items() if v} == {"Rotor": 5}
    assert g.boxes[(0, 0, 0)] == {"Rotor": 171, "Reinforced Iron Plate": 297, "Cable": 7}
    assert sorted(n for n, *_ in g.gone) == ["Assembler"] + ["ConveyorBelt"] * 3 + ["StorageContainer"] * 3
    assert "297 Reinforced Iron Plate" in r["report"]


def test_an_assembler_in_a_line_is_never_a_cell():
    g = Cell(fed=True)
    assert "left it standing" in assembly.remove_cell(g, 0, 500, 0)["error"] and not g.gone


@pytest.mark.parametrize("text, groups", [
    ("remove the last line you built", ("last", None)), ("remove the smart plating assembler", (None, "smart plating")),
    ("take down the smart plating assembler by the space elevator", (None, "smart plating")),
    ("tear down the screw line", None), ("dismantle everything", None)])
def test_remove_words(text, groups):
    m = assembly.REMOVE_RE.match(text)
    assert (m.groups() if m else None) == groups


def test_pay_only_as_many_as_asked():
    g = Elevator()
    assert "30 Automated Wiring" in ask.pay(g, "Automated Wiring", 30)["report"] and g.paid == 30
    g = Elevator()
    g.inv = {"Automated Wiring": 50}
    assert "put 20 in a container first" in ask.pay(g, "Automated Wiring", 30)["error"] and g.paid == 0
