"""Splitter/merger side openings are matched to a row of machines by side, so belts never cross (Dec 30)."""
from sfagent.macros import side_ports


def c(d, x, y):
    return {"dir": d, "cx": x, "cy": y, "cz": -2.6}


def test_merger_on_steves_plate_line_gives_the_east_smelter_the_east_input():
    # Real numbers from the plate line at (-1667, -304): the east smelter got the west input and its belt looped over.
    mg = {"x": -1667.3, "y": -303.7, "connections": [c("in", -1667.3, -302.7), c("out", -1667.3, -304.7),
                                                     c("in", -1666.3, -303.7), c("in", -1668.3, -303.7)]}
    west, east = c("out", -1667.3, -292.7), c("out", -1657.3, -292.7)
    for row in ([west, east], [east, west]):
        got = side_ports(mg, "in", row)
        pick = {id(r): (p["cx"], p["cy"]) for r, p in zip(row, got)}
        assert pick[id(west)] == (-1667.3, -302.7) and pick[id(east)] == (-1666.3, -303.7)


def test_splitter_three_machines_left_middle_right_any_yaw():
    sp = {"x": 0.0, "y": 0.0, "connections": [c("in", -1, 0), c("out", 1, 0), c("out", 0, 1), c("out", 0, -1)]}
    a, b, d = c("in", 10, 10), c("in", 10, 0), c("in", 10, -10)
    got = side_ports(sp, "out", [d, a, b])
    assert [(p["cx"], p["cy"]) for p in got] == [(0, -1), (0, 1), (1, 0)]
