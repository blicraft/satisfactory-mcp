"""Long belts: the route planner on a made-up height map (Steve, Dec 29: screws from the plateau to the Assemblers)."""
from sfagent import belts


def _grid_call(nx=30, ny=30, step=4.0, cliff_y=None, wall_x=None):
    """A flat field 120 x 120 m; optionally a 25 m drop at y >= cliff_y, and machines along x = wall_x."""
    floor, top = [], []
    for j in range(ny):
        for i in range(nx):
            z = 0.0 if cliff_y is None or j * step < cliff_y else -25.0
            floor.append(z)
            top.append(z + (3.0 if wall_x is not None and abs(i * step - wall_x) < 1 and j * step < 100 else 0.0))

    def call(name, **a):
        if name == "ground_grid":
            return {"x0": 0.0, "y0": 0.0, "step": step, "nx": nx, "ny": ny, "floor": floor, "top": top}
        if name == "lightweight_list":
            return {"items": []}
        raise AssertionError(name)
    return call


def _grid(call):
    g = belts.Grid.__new__(belts.Grid)
    r = call("ground_grid")
    g.x0, g.y0, g.step, g.nx, g.ny = r["x0"], r["y0"], r["step"], r["nx"], r["ny"]
    g.floor = r["floor"]
    g.blocked = [t - f > belts.STAND_M for f, t in zip(r["floor"], r["top"])]
    return g


def test_a_cliff_gets_one_lift_and_hops_stay_short():
    g = _grid(_grid_call(cliff_y=60))
    cells = g.path((20, 8), [(20, 108)])
    steps = belts.plan(g, cells)
    lifts = [s for s in steps if s[0] == "lift"]
    assert len(lifts) == 1
    (a, b, za, zb) = lifts[0][1]
    assert za == 0.0 and zb == -25.0
    cur = (20, 8)
    for kind, what in steps:  # every hop starts where the last one (or the lift) ended
        if kind == "hop":
            assert ((what[0] - cur[0]) ** 2 + (what[1] - cur[1]) ** 2) ** 0.5 <= belts.PLAN_HOP_M + 0.1
            cur = what
        else:
            cur = what[1]


def test_the_route_goes_round_machines():
    g = _grid(_grid_call(wall_x=60))
    cells = g.path((20, 40), [(100, 40)])
    assert cells
    assert any(j * g.step >= 100 for _, j, _ in cells)  # round the end of the row of machines
    assert not any(not g.ok(i, j) for i, j, _ in cells)


def test_no_route_when_walled_in():
    g = _grid(_grid_call())
    for i in range(g.nx):
        g.blocked[10 * g.nx + i] = True  # a wall right across
    assert g.path((20, 8), [(20, 108)]) is None


def test_belt_orders_parse():
    m = belts.BELT_RE.match("belt screws to the reinforced plate assembler")
    assert m and m.group(1) == "screws" and "reinforced plate" in m.group(2)


def test_belt_orders_name_an_assembler_and_its_ingredient():
    assert belts.parse_order("belt screws to the reinforced plate assembler") == ("Screws", "Reinforced Iron Plate")
    assert belts.parse_order("send rods to the frame assembler") == ("Iron Rod", "Modular Frame")
    assert belts.parse_order("belt screws to the rotor") == ("Screws", "Rotor")
    assert belts.parse_order("belt wire to the rotor") is None  # not something a Rotor takes
    assert belts.parse_order("bring wire to me") is None


def test_a_hop_is_one_belt_straight_on_without_a_merger():
    calls = []

    def call(name, **a):
        calls.append(name)
        if name == "ground_grid":
            return {"floor": [0.0] * 25, "top": [0.0] * 25}
        if name == "get_ground_z":
            return {"z": 0.0}
        if name == "build_belt":
            return {"built": "Build_ConveyorBeltMk1_C", "freeEnd": {"x": a["to_x"], "y": a["to_y"], "z": 1.0},
                    "startSnap": "game", "joinedStart": True}
        raise AssertionError(name)
    R = belts.Run(call)
    e = R.hop({"x": 0.0, "y": 0.0, "z": 1.0}, (30.0, 0.0), 30.0)
    assert e and abs(e["x"] - 30.0) < 0.1
    assert "build" not in calls
    assert [k for k, _ in R.pieces] == ["pole", "belt"]


def test_a_thin_belt_between_the_samples_is_gone_round():
    # Dec 30: a belt 1 m wide along y = 31, x 0..80; samples every 2 m (even y) never land on it.
    def call(name, **a):
        if name == "lightweight_list":
            return {"items": []}
        nx, ny = int((a["x1"] - a["x0"]) / a["step_m"]) + 1, int((a["y1"] - a["y0"]) / a["step_m"]) + 1
        top = [1.2 if abs(a["y0"] + j * a["step_m"] - 31) < 0.5 and 0 <= a["x0"] + i * a["step_m"] <= 80 else 0.0
               for j in range(ny) for i in range(nx)]
        return {"x0": a["x0"], "y0": a["y0"], "step": a["step_m"], "nx": nx, "ny": ny, "floor": [0.0] * len(top), "top": top}
    g = belts.Grid(call, (40.0, 0.0), (40.0, 60.0), margin=60.0)
    assert not any(g.coarse)
    cells = g.path((40.0, 0.0), [(40.0, 60.0)])
    assert all(x <= 0 or x >= 80 for x, y in (g.xy(i, j) for i, j, _ in cells) if y == 32)  # the row the belt is in
