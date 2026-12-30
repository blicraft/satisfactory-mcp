"""Stop at a count (Steve, Dec 30)."""
from sfagent import quota


def test_steves_order_parses():
    said = "rusty i only need 1000 plates in the space elevator shutdown the factories once 1000 smart plating has been acheived"
    assert quota.parse(said) == ("Smart Plating", 1000)
    assert quota.parse("stop when 1,000 versatile frameworks are in") == ("Versatile Framework", 1000)
    assert quota.parse("build smart plating for the space elevator") is None
    assert quota.RESUME_RE.search("resume smart plating")


def test_take_into_inventory_parses():
    from sfagent import storage
    m = storage.TAKE_RE.match("I need 200 reinforced iron plates in my inventory")
    assert m and m.group(1) == "200" and m.group(2) == "reinforced iron plates"
