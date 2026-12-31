"""A full-node tower keeps the old line's first splitter; the belt into it must carry the whole node (Dec 30)."""
from sfagent import belts, factory


def test_the_kept_first_belt_is_swapped_by_its_own_start():
    log = []

    def call(tool, /, **a):
        log.append((tool, a))
        if tool == "get_machine_status":
            return {"machines": [
                {"class": "Build_MinerMk1_C", "x": 0, "y": 0, "z": 0, "connections": [{"dir": "out", "cx": 0, "cy": 8, "cz": 1, "connected": True}]},
                {"class": "Build_ConveyorAttachmentSplitter_C", "x": 0, "y": 13, "z": 1,
                 "connections": [{"dir": "in", "cx": 0, "cy": 12, "cz": 1, "connected": False}]}]}
        return {"dismantled": 1} if tool == "dismantle" else {"built": "belt", "to": "splitter"}
    belts.set_tier(2)
    try:
        assert factory.faster_first_belt(call, {"x": 0, "y": 0, "z": 0}, {"x": 0, "y": 13, "z": 1}) is None
    finally:
        belts.set_tier(1)
    gone = [a for n, a in log if n == "dismantle"]
    assert len(gone) == 1 and gone[0]["name"] == "ConveyorBelt" and gone[0]["y"] == 8 and gone[0]["radius_m"] < 1
    assert [a["query"] for n, a in log if n == "build_belt"] == ["Conveyor Belt Mk.2"]
