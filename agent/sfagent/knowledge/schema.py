"""Record types for the bot's knowledge store.

Records come from videos (via extraction) or from the bot's own successful
builds. Every record carries its source and a review status.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

STATUSES = ("unreviewed", "approved", "rejected")


@dataclass
class Source:
    kind: str  # "youtube", "self", "file"
    ref: str  # video id, run id or file path
    title: str = ""
    channel: str = ""
    timestamp: str = ""  # "MM:SS" or "HH:MM:SS" where the relevant part starts


@dataclass
class Machine:
    building: str
    recipe: str
    count: float
    clock_speed: float = 100.0


@dataclass
class BuildRecipe:
    title: str
    goal_item: str
    target_rate_per_min: float
    source: Source
    tier: int | None = None
    machines: list[Machine] = field(default_factory=list)
    inputs: dict[str, float] = field(default_factory=dict)
    layout_notes: str = ""
    status: str = "unreviewed"
    kind: str = "build_recipe"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Tip:
    text: str
    source: Source
    topic: str = ""
    status: str = "unreviewed"
    kind: str = "tip"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def record_from_dict(d: dict[str, Any]) -> BuildRecipe | Tip:
    """Build a record from a dict (for example, LLM JSON output). Raises ValueError on bad input."""
    if not isinstance(d, dict):
        raise ValueError("record must be an object")
    kind = d.get("kind")
    src = d.get("source") or {}
    if not isinstance(src, dict):
        raise ValueError("source must be an object")
    source = Source(
        kind=str(src.get("kind", "youtube")),
        ref=str(src.get("ref", "")),
        title=str(src.get("title", "")),
        channel=str(src.get("channel", "")),
        timestamp=str(src.get("timestamp", "")),
    )
    status = d.get("status", "unreviewed")
    if status not in STATUSES:
        status = "unreviewed"
    if kind == "tip":
        text = str(d.get("text", "")).strip()
        if not text:
            raise ValueError("tip needs text")
        return Tip(text=text, source=source, topic=str(d.get("topic", "")), status=status)
    if kind == "build_recipe":
        title = str(d.get("title", "")).strip()
        goal = str(d.get("goal_item", "")).strip()
        if not title or not goal:
            raise ValueError("build_recipe needs title and goal_item")
        machines = []
        for m in d.get("machines") or []:
            machines.append(
                Machine(
                    building=str(m["building"]),
                    recipe=str(m.get("recipe", "")),
                    count=float(m.get("count", 1)),
                    clock_speed=float(m.get("clock_speed", 100.0)),
                )
            )
        tier = d.get("tier")
        return BuildRecipe(
            title=title,
            goal_item=goal,
            target_rate_per_min=float(d.get("target_rate_per_min", 0) or 0),
            source=source,
            tier=int(tier) if tier is not None else None,
            machines=machines,
            inputs={str(k): float(v) for k, v in (d.get("inputs") or {}).items()},
            layout_notes=str(d.get("layout_notes", "")),
            status=status,
        )
    raise ValueError(f"unknown record kind: {kind!r}")
