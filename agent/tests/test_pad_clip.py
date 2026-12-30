"""Belts must not clip foundations (Dec 30, Steve: "I don't want any clipping with belts")."""
from sfagent.macros import _along, _in_cell, pad_cells, pad_clear


def at(u, v=0.0):
    return _along(0.0, 0.0, 0.0, u, v)  # items flow +y from the node at (0, 0)


def cells_for(u_hi=40.0):
    return pad_cells([at(u, v) for u in (12.0, u_hi) for v in (-9.0, 9.0)], None)


def test_rod_line_first_belt_climbs_two_metres_so_the_pad_starts_after_it():
    # Real rod line: Miner output 2 m under the pad's top; the belt from it ran through the pad's edge.
    z0, top = -5.57, -2.65
    cells = pad_clear(cells_for(), at, top, z0 + 1.0, u_in=18.0)
    for u in [8 + 0.5 * k for k in range(13)]:  # the belt's low stretch, up to about u=14.5
        assert not any(_in_cell(c, at(u)) for c in cells), u
    assert any(_in_cell(c, at(24.0)) for c in cells)  # the rest of the line still has its pad


def test_plate_line_splitter_by_the_miner_stands_on_the_pad():
    # Real plate line: the splitter 13 m from the node was left on the sand (cells within 14 m of a node were skipped).
    cells = pad_clear(cells_for(), at, -3.76, -3.76 + 0.5, u_in=12.0)  # the Miner's output clear of the pad's top
    assert any(_in_cell(c, at(13.0), 0.5) for c in cells)
    assert not any(_in_cell(c, at(u, v)) for c in cells for u in (0.0, 7.5) for v in (-3.5, 3.5))  # Miner footprint
