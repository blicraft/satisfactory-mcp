"""Where a tower goes: near the Miner's height, not just near it (Dec 30)."""
from sfagent.factory import find_site


def call(name, **a):
    if name == "ground_grid":  # a 33 m plateau north of y = 40, water west of x = -80, low ground elsewhere
        z = 27.0 if a["y0"] >= 40 else -30.0 if a["x0"] < -80 else 27.0 if a["y1"] > 40 else -6.0
        return {"floor": [z] * 20}
    if name == "find_buildables":  # the old line round the Miner
        return {"items": [{"x": x, "y": 0.0} for x in range(-20, 60, 8)]}
    return {"items": []}


def test_a_site_at_the_miners_height_beats_a_nearer_plateau():
    assert find_site(call, (0.0, 0.0), nv=7, z=-6.0)["z1"] < 0
    s = find_site(call, (0.0, 0.0), nv=7, z=-6.0)
    assert not (s["oy"] - 4 <= 0 <= s["oy"] + 60 and s["ox"] - 4 <= 52 and s["ox"] + 44 >= -20)  # off the old line


def test_no_clear_patch_is_none():
    assert find_site(lambda n, **a: {"floor": [-30.0]} if n == "ground_grid" else {"items": []}, (0.0, 0.0), z=0.0) is None


def test_naming_a_product_rebuilds_only_that_line(monkeypatch):
    from types import SimpleNamespace as NS
    from sfagent import advisor, crew
    steps = [advisor.Step(p, "efficient", {"product": p}) for p in ("Iron Rod", "Iron Plate")]
    monkeypatch.setattr(crew, "efficient_steps", lambda c: (list(steps), []))
    got = []
    me = NS(_call=None, say=lambda *a: None, _assign=lambda o: got.append([s.args["product"] for s in o.steps]), pending={})
    for text in ("rebuild the rod line on the pure iron node to be bigger and more efficient",
                 "rebuild the lines on the pure iron nodes to be more efficient"):
        assert crew.Crew._advice(me, "Rusty", text, {"sender": "Steve", "id": 1})
    assert got == [["Iron Rod"], ["Iron Rod", "Iron Plate"]]
