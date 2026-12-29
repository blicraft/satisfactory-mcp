"""Rusty watches milestones and research (Steve, Dec 29): says what unlocked, what it means, and offers lines for
the next milestone without building anything until the player says yes."""
from sfagent.research import ProgressWatch, status_text


def game(states):
    it = iter(states)
    cur = {}

    def call(tool, **a):
        if tool == "get_progress":
            cur.clear()
            cur.update(next(it))
            return dict(cur)
        return {}
    return call


BASE = {"activeMilestone": "Field Research", "unlockedBuildings": ["Constructor", "Conveyor Splitter", "Conveyor Merger"],
        "unlockedItemRecipes": ["Iron Ingot", "Iron Plate", "Iron Rod", "Screw", "Wire", "Cable", "Concrete"],
        "milestoneCost": [{"item": "Wire", "need": 300, "paid": 200}, {"item": "Screws", "need": 300, "paid": 300}],
        "inventory": {"Wire": 50}}


def test_status_says_what_the_milestone_still_needs():
    assert status_text(game([BASE])) == "Field Research still needs 100 Wire (you carry 50)."


def test_watch_reports_paid_off_unlocks_tips_and_offers_lines_for_the_next_milestone():
    paid = {**BASE, "milestoneCost": [{"item": "Wire", "need": 300, "paid": 300}, {"item": "Screws", "need": 300, "paid": 300}]}
    done = {**paid, "activeMilestone": "Part Assembly",
            "unlockedBuildings": BASE["unlockedBuildings"] + ["Assembler", "Miner Mk.2"],
            "unlockedItemRecipes": BASE["unlockedItemRecipes"] + ["Copper Sheet"],
            "milestoneCost": [{"item": "Copper Sheet", "need": 200, "paid": 0}, {"item": "Screws", "need": 500, "paid": 0}]}
    call = game([BASE, paid, done, done])
    w = ProgressWatch()
    assert w.check(call, "Rusty") == ([], None)  # first look: just takes note
    msgs, plan = w.check(call, "Rusty")
    assert msgs == ["Field Research is paid off. Finish it at the HUB and I'll look at what it unlocks."] and plan is None
    msgs, plan = w.check(call, "Rusty", lines=[{"product": "Screw"}])
    text = " ".join(msgs)
    assert "Field Research done! Unlocked: Assembler, Miner Mk.2, Copper Sheet." in text
    assert "Miner Mk.2 mines twice as fast" in text and "Assemblers take two inputs" in text
    assert "Next up: Part Assembly, needs 200 Copper Sheet, 500 Screws." in text
    # A Copper Sheet line is offered; Screws already have a line of mine, so none is offered for them.
    assert [s.args["product"] for s in plan.steps] == ["Copper Sheet"] and plan.steps[0].tool == "build_line"
