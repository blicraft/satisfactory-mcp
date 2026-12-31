import math

from sfagent import power


def m(x, y, z):
    return {"class": "Build_SmelterMk1_C", "x": x, "y": y, "z": z, "free": 1, "powerSockets": [{"px": x, "py": y, "pz": z}]}


def test_two_machines_a_pole_and_never_across_floors():
    gs = power.pairs([m(0, 0, 0), m(10, 0, 0), m(20, 0, 0), m(0, 0, 12), m(10, 0, 12)])
    assert [len(g) for g in gs] == [2, 1, 2]
    assert all(len({q["z"] for q in g}) == 1 for g in gs)


def test_route_spans_stay_short_on_a_climb():
    floor = {(i, j): (0.0 if i < 10 else min(160.0, (i - 9) * 40.0)) for i in range(-2, 30) for j in range(-3, 4)}
    a, b = (0.0, 0.0, 7.0), (400.0, 0.0, 167.0)
    way = power.route(floor, 20.0, a, b)
    pts = [a] + [(x, y, z + power.POLE_UP) for x, y, z in way] + [b]
    assert way and all(math.dist(p, q) <= power.SPAN_M for p, q in zip(pts, pts[1:]))


def test_route_says_no_at_a_sheer_wall():
    floor = {(i, j): (0.0 if i < 10 else 160.0) for i in range(-2, 30) for j in range(-3, 4)}
    assert power.route(floor, 20.0, (0.0, 0.0, 7.0), (400.0, 0.0, 167.0)) is None


def test_demand_counts_the_clock():
    assert power.demand([m(0, 0, 0)]) == 4
    assert power.demand([dict(m(0, 0, 0), clockPercent=50)]) < 2


def test_poles_stand_clear_of_belts():
    m = {"x": 0, "y": 0, "connections": [{"cx": 3, "cy": 0, "peer": {"class": "Box", "x": 13, "y": 0}},
                                         {"cx": -3, "cy": 0, "peer": {"class": "Box", "x": -13, "y": 0}}]}
    spots = power._spots([m])
    assert spots and all(abs(y) >= 1.5 for x, y in spots if 3 <= abs(x) <= 13)
