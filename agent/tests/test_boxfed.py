"""Towers fed from containers (Dec 31)."""
from types import SimpleNamespace as NS

from sfagent import boxfed, crew


def test_orders_from_storage_need_no_model():
    for said, want in (("build a modular frame tower from the depot", "Modular Frame"),
                       ("make rotors using what's in the containers", "Rotor"),
                       ("build a copper sheet line from the depot", "Copper Sheet"),
                       ("make reinforced iron plates out of the stock on hand", boxfed.RIP)):
        got = []
        me = NS(_call=lambda n, **a: {"positionMeters": {"x": 1, "y": 2}}, say=lambda *a: None, _assign=got.append, pending={})
        assert crew.Crew._advice(me, "Rusty", said, {"sender": "Steve", "id": 1}), said
        a = got[0].steps[0].args
        assert a["product"] == want and a["from_storage"]
    for said in ("build a modular frame line", "get me 50 rotors from storage", "make a reinforced iron plate line"):
        assert boxfed.product_of(said) is None, said


def test_even_shares_capped_at_a_box():
    n, fill = boxfed.amounts("Modular Frame", {"Iron Plate": 7646, "Screws": 51847, "Iron Rod": 10649}, 3)
    assert n == 283 and fill == {"Iron Plate": 2547, "Screws": 5094, "Iron Rod": 1698}
    n, fill = boxfed.amounts("Rotor", {"Screws": 10**6, "Iron Rod": 10**6}, 1)
    assert fill["Screws"] <= 12000 and fill["Iron Rod"] <= 4800


def test_nothing_on_a_tile_seam_and_boxes_feeding_machines_are_not_stock():
    wide = boxfed.NV * boxfed.CELL
    for v in (*boxfed.BOX_V, boxfed.SIDE_V):  # measured in game: 5 m in from the edge, 7 m between boxes
        assert 5 <= v <= wide - 5 and 0.4 < v % 8 < 7.6
    assert boxfed.BOX_V[1] - boxfed.BOX_V[0] >= 7 and 0.4 < boxfed.V0 % 8 < 7.6
    box = lambda x, c: {"x": x, "y": 0, "z": 0, "storedItems": {"Screws": 5}, "connections": [{"dir": "out", "connected": c}]}
    call = lambda n, **a: {"machines": [box(1, False), box(9, True)]}
    assert boxfed.stock(call, (0, 0, 0), 48) == {"Screws": 5}


def test_carry_stops_when_the_box_is_full_and_keeps_the_players_things():
    log = []
    def call(n, **a):
        log.append((n, a))
        if n == "get_player_inventory":
            return {"items": [{"item": "Concrete"}, {"item": "Screws"}]}
        return {"taken": {"Screws": a["take"][0]["count"]}} if "take" in a else {"moved": {"Screws": 1000}}
    assert boxfed.carry(call, "Screws", 9000, (0, 0, 0), 48, {"x": 99, "y": 0, "z": 0}) == 1000
    assert log[-1][1]["keep"] == ["Concrete"]


def test_a_failed_tower_is_cleared_and_its_floors_used_again(monkeypatch, tmp_path):
    import json
    f = tmp_path / "p.json"
    monkeypatch.setattr(boxfed, "PIECES", f)
    pieces = [["tile", "", {"x": 0, "y": 0, "z": 0}], ["machines", "AssemblerMk1", {"x": 1, "y": 0, "z": 0}]]
    log = []
    call = lambda n, **a: log.append(n) or {}
    for ok, want in ((True, None), (False, {"ox": 1})):
        f.write_text(json.dumps({"product": "Rotor", "site": {"ox": 1}, "ok": ok, "pieces": pieces}))
        assert boxfed._failed(call, "Rotor") == want
    assert log == ["dismantle"]  # the floor stays


def test_fewest_floors_that_use_the_stock_in_time():
    assert boxfed.floors_for("Rotor", {"Screws": 36565, "Iron Rod": 5555}) == 2  # a box of screws is 480 rotors
    assert boxfed.floors_for("Modular Frame", {"Iron Plate": 7646, "Screws": 51847, "Iron Rod": 10649}) == 2
    assert boxfed.floors_for("Modular Frame", {"Iron Plate": 14000, "Screws": 51847, "Iron Rod": 12000}) == 3


def test_refill_keeps_what_was_asked_and_restores_clocks_first(monkeypatch, tmp_path):
    import json
    got = []
    me = NS(_call=lambda n, **a: {}, say=lambda *a: None, _assign=got.append, pending={})
    said = "refill the versatile framework towers with the spare modular frames, keep 900"
    assert crew.Crew._advice(me, "Rusty", said, {"sender": "Steve", "id": 1})
    assert got[0].steps[0].tool == "refill_towers" and got[0].steps[0].args == {"keep": 900}
    f = tmp_path / "c.json"
    f.write_text(json.dumps({t: [{"class": "M", "x": i, "y": 0, "z": 0, "restore": 88}] for i, t in enumerate(boxfed.FRAME_BOXES)}))
    monkeypatch.setattr(boxfed, "CLOCKS", f)
    for broken, want in ((False, {"tower1": 255, "tower2": 256}), (True, {"tower1": 255})):
        store = {(0, 0, 98): 685, (500, 0, 0): 726}
        hand, log = [0], []
        def call(n, **a):
            log.append(n)
            at = (a.get("near_x"), a.get("near_y"), a.get("near_z"))
            if n == "list_storages":
                return {"storages": [dict(zip("xyz", k)) for k in store]}
            if n == "get_machine_status":
                return {"machines": [{**dict(zip("xyz", at)), "storedItems": {"Modular Frame": store[at]}, "connections": []}]}
            if n == "set_clock":
                return {"error": "no machine"} if broken and a["x"] == 1 else {"clockPercent": a["percent"]}
            if n == "stash" and "take" in a:
                k = min(a["take"][0]["count"], store[at])
                store[at] -= k
                hand[0] += k
                return {"taken": {"Modular Frame": k}}
            if n == "stash":
                k, hand[0] = hand[0], 0
                return {"moved": {"Modular Frame": k}}
            return {"items": []}
        r = boxfed.refill(call, 900)
        assert r["put"] == want and sum(store.values()) == 1411 - sum(want.values()) and bool(r["problems"]) == broken
        assert log.index("save_game") < log.index("set_clock") < log.index("stash")
    assert "error" in boxfed.refill(call, 5000)


def test_stock_sees_the_whole_stack():
    def call(n, near_z, **a):
        return {"machines": [{"x": 0, "y": 0, "z": z, "storedItems": {"Screws": 1}, "connections": []}
                             for z in range(-14, 122, 4) if abs(z - near_z) <= a["radius_m"]]}
    assert boxfed.stock(call, (0, 0, 52), 71) == {"Screws": 34}


def test_copper_sheets_use_all_the_ingots():
    have = {"Copper Ingot": 4072}
    assert boxfed.floors_for("Copper Sheet", have) == 2
    assert boxfed.amounts("Copper Sheet", have, 2) == (1018, {"Copper Ingot": 2036})


def test_the_depot_is_where_the_ingredients_are():
    box = lambda x, i, n: {"x": x, "y": 0, "items": [{"item": i, "count": n}]}
    bs = [box(0, "Wire", 500), box(5, "Wire", 500), box(9, "Copper Ingot", 10), box(900, "Copper Ingot", 400)]
    assert boxfed.depot(bs, {"Copper Ingot": 2})["x"] == 900


def test_his_copper_sheet_order():
    assert boxfed.product_of("I need a copper sheet production line") == "Copper Sheet"


def test_encased_beams():
    assert boxfed.product_of("build an encased industrial beam line") == "Encased Industrial Beam"
    assert boxfed.product_of("put the encased industrial beams in my inventory") is None
    have = {"Steel Beam": 3722, "Concrete": 25000}
    assert boxfed.floors_for("Encased Industrial Beam", have) == 1
    assert boxfed.amounts("Encased Industrial Beam", have, 1) == (600, {"Steel Beam": 1800, "Concrete": 3600})


def test_the_depot_when_one_part_is_elsewhere():
    box = lambda x, i, n: {"x": x, "y": 0, "items": [{"item": i, "count": n}]}
    assert boxfed.depot([box(0, "Wire", 5), box(90, "Concrete", 9000), box(300, "Steel Beam", 90)], {"Steel Beam": 3, "Concrete": 6})["x"] == 90
