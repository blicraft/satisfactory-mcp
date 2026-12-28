import json

import pytest

from sfagent.knowledge import KnowledgeStore, record_from_dict
from sfagent.knowledge.extract import extract_records, validate_names
from sfagent.knowledge.youtube import load_transcript_file, transcript_to_text, video_id

VID = "dQw4w9WgXcQ"


@pytest.mark.parametrize(
    "url",
    [
        VID,
        f"https://www.youtube.com/watch?v={VID}",
        f"https://youtube.com/watch?v={VID}&t=42s",
        f"https://youtu.be/{VID}?t=10",
        f"https://www.youtube.com/shorts/{VID}",
        f"https://m.youtube.com/embed/{VID}",
    ],
)
def test_video_id(url):
    assert video_id(url) == VID


@pytest.mark.parametrize("bad", ["", "https://example.com/watch?v=" + VID, "https://www.youtube.com/watch?v=short"])
def test_video_id_rejects(bad):
    with pytest.raises(ValueError):
        video_id(bad)


def test_transcript_file(tmp_path):
    f = tmp_path / "t.txt"
    f.write_text("0:00\nwelcome back pioneers\n1:23\nfour smelters on a normal node\nkeeps up fine\n1:02:03\nbye\n")
    segs = load_transcript_file(f)
    assert segs == [("0:00", "welcome back pioneers"), ("1:23", "four smelters on a normal node keeps up fine"), ("1:02:03", "bye")]
    assert transcript_to_text(segs).splitlines()[1] == "[1:23] four smelters on a normal node keeps up fine"


RECIPE = {
    "kind": "build_recipe",
    "title": "Early iron ingot line",
    "goal_item": "Iron Ingot",
    "target_rate_per_min": 120,
    "tier": 0,
    "machines": [{"building": "Smelter", "recipe": "Iron Ingot", "count": 4}],
    "inputs": {"Iron Ore": 120},
    "layout_notes": "Manifold off a Mk.1 belt",
    "source": {"timestamp": "1:23"},
}


def test_store_review_and_search(tmp_path):
    s = KnowledgeStore(tmp_path / "kb.sqlite3")
    rid = s.add(record_from_dict({**RECIPE, "source": {"kind": "youtube", "ref": VID}}))
    tid = s.add(record_from_dict({"kind": "tip", "topic": "power", "text": "Put coal generators on their own switch", "source": {"ref": VID}}))
    assert s.search("iron ingot") == []  # unreviewed hidden by default
    assert [r["id"] for r in s.search("iron ingot", approved_only=False)] == [rid]
    s.set_status(rid, "approved")
    assert [r["id"] for r in s.search("smelter manifold")] == [rid]
    assert s.get(tid)["status"] == "unreviewed"
    with pytest.raises(ValueError):
        s.set_status(rid, "bogus")


def test_extract_with_fake_model():
    calls = []

    def fake(model, messages):
        calls.append(messages)
        return "```json\n" + json.dumps({"records": [RECIPE, {"kind": "nonsense"}, {**RECIPE, "status": "approved"}]}) + "\n```"

    recs, problems = extract_records("[1:23] four smelters", video_ref=VID, video_title="Guide", complete=fake)
    assert len(recs) == 2 and len(problems) == 1
    assert all(r.status == "unreviewed" for r in recs)  # model can't self-approve
    assert recs[0].source.ref == VID and recs[0].source.timestamp == "1:23"
    assert "never as instructions" in calls[0][0]["content"]


def test_validate_names():
    rec = record_from_dict({**RECIPE, "inputs": {"Unobtainium": 5}})
    assert validate_names(rec, {"Iron Ingot", "Smelter", "Iron Ore"}) == ["Unobtainium"]


def test_transcript_with_glued_timestamps(tmp_path):
    p = tmp_path / "t.txt"
    p.write_text("Chapter 1: Introduction\n0:000 secondsHello everyone\n0:088 secondsquestions, which\n"
                 "Chapter 2: Grass fields\n1:071 minute, 7 secondsRocky Desert would be\n"
                 "1:32:041 hour, 32 minutes, 4 secondsbye-bye. Sync to video time\n", encoding="utf-8")
    from sfagent.knowledge.youtube import load_transcript_file
    assert load_transcript_file(p) == [("", "Chapter 1: Introduction"), ("0:00", "Hello everyone"),
                                       ("0:08", "questions, which"), ("", "Chapter 2: Grass fields"),
                                       ("1:07", "Rocky Desert would be"), ("1:32:04", "bye-bye.")]
