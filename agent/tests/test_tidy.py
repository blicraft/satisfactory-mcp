"""Steve, Dec 31: "clean up any factories, lines, or machines that are not essential to the mission"."""
import pytest

from sfagent import tidy

ASM, BOX = "Build_AssemblerMk1_C", "Build_StorageContainerMk1_C"


class Game:
    def __init__(self):
        at = lambda c, x: {"class": c, "x": x, "y": 0, "z": 0, "storage": c == BOX, "makes": {}, "takes": {}}
        #              alone         empty, alone  empty, feeds  a machine     full, alone   part of the HUB
        self.nodes = [at(ASM, 10), at(BOX, 20), at(BOX, 30), at(ASM, 40), at(BOX, 50), at("Build_StorageIntegrated_C", 60)]
        self.links, self.inv, self.depot, self.gone = [{"from": 2, "to": 3}], {"Cable": 7}, {"Cable": 100}, []

    def __call__(self, tool, **a):
        if tool == "conveyor_network":
            return {"nodes": self.nodes, "links": self.links}
        if tool == "list_storages":
            return {"storages": [{"x": 50, "y": 0, "z": 0, "items": [{"item": i, "count": n} for i, n in self.depot.items()]}]}
        if tool == "get_player_inventory":
            return {"items": [{"item": i, "count": n} for i, n in self.inv.items() if n]}
        if tool == "dismantle":
            self.gone.append(a["x"])
            self.inv["Cable"] += 10
        if tool == "stash":
            for t in a.get("take", []):
                self.depot[t["item"]] -= t["count"]
                self.inv[t["item"]] += t["count"]
            if "keep" in a:
                n, self.inv["Cable"] = self.inv["Cable"], 0
                self.depot["Cable"] += n
                return {"moved": {"Cable": n}}
        return {}


def test_only_what_no_belt_touches_and_nothing_is_lost():
    g = Game()
    found = tidy.idle(g)
    assert [f["x"] for f in found] == [10, 20]
    assert tidy.summary(found) == "the Assembler at (10, 0) and 1 empty box"
    r = tidy.clean(g, found)
    assert g.gone == [10, 20] and g.inv["Cable"] == 7 and g.depot["Cable"] == 120 and "20 Cable" in r["report"]


def test_something_belted_since_the_list_was_made_stays():
    g = Game()
    found = tidy.idle(g)
    g.links.append({"from": 1, "to": 0})
    assert "in use" in tidy.clean(g, found)["report"] and not g.gone


@pytest.mark.parametrize("text, hit", [
    ("clean up any factories, lines, or machines that are not essential to the mission", True), ("remove the empty containers", True),
    ("remove the smart plating assembler", False), ("clean out all of the containers", False), ("dismantle everything", False)])
def test_words(text, hit):
    assert bool(tidy.CLEAN_RE.search(text)) == hit


def test_one_box_read_twice_is_one_place():
    from sfagent import ask
    for z in (0.5, -15.5, -7.5, 8.5, 26.21, 7.0):
        assert ask._at({"x": -1101.0, "y": -1250.0, "z": z}) == ask._at({"x": -1100.9999, "y": -1250.0001, "z": z - 0.0098})
        assert ask._at({"x": -1101.0, "y": -1250.0, "z": z}) == ask._at({"x": -1101.0, "y": -1250.0, "z": z + 0.0098})
