"""Benchmark: score models on set jobs in the pretend game, including tokens used.

Each scenario starts a fresh pretend world, runs one agent with the model under
test, then lets the factory run for a minute and measures what actually reaches
storage. Score = measured rate / target rate (capped at 1). Results are
appended to a JSONL file so runs of different models can be compared later.

  sfagent bench --model ollama/<model> --model anthropic/<model> --toolset both --repeat 3
  sfagent bench-report
"""

from __future__ import annotations

import json
import statistics
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

from .fakegame.world import FakeWorld
from .llm import ChatModel
from .loop import Agent
from .mcp_client import InProcessTransport, McpServer, ToolRouter


@dataclass
class Scenario:
    name: str
    goal: str
    item: str
    target_per_min: float
    bot: str | None = None
    max_steps: int = 30
    needs_full_tools: bool = False  # can't be done with whole-line actions alone


SCENARIOS = [
    Scenario("iron_line", "Build a working iron ingot line and confirm ingots reach storage.", "Iron Ingot", 30),
    Scenario("iron_60", "Get at least 60 iron ingots per minute into storage from one iron node.", "Iron Ingot", 60),
    Scenario("concrete", "Make concrete from limestone and send it to storage.", "Concrete", 10),
    Scenario("bot_copper", "Build a copper ingot line.", "Copper Ingot", 30, bot="Rusty"),
    Scenario("wire", "Make Wire from copper ore and send it to storage. Wire needs copper ingots first.",
             "Wire", 15, needs_full_tools=True),
]


@dataclass
class BenchResult:
    scenario: str
    model: str
    toolset: str
    success: bool
    score: float
    rate_per_min: float
    finished: bool
    steps: int
    tool_calls: int
    prompt_tokens: int
    completion_tokens: int
    sent_chars: int
    seconds: float
    summary: str
    notes: list[str] = field(default_factory=list)
    at: str = ""


def _stored(world: FakeWorld, item: str) -> float:
    return sum(t.stored.get(item, 0.0) for t in world.things if t.kind.storage)


def run_scenario(sc: Scenario, model: ChatModel, model_name: str, toolset: str = "simple") -> BenchResult:
    clock = {"t": 0.0}
    world = FakeWorld(clock=lambda: clock["t"])
    router = ToolRouter([McpServer("game", InProcessTransport(world)).connect()])
    notes = []
    if sc.bot:
        world.call("spawn_bot", {"name": sc.bot, "x": 0, "y": 0, "z": 10})
    agent = Agent(router, model, sc.goal, bot=sc.bot, toolset=toolset, max_steps=sc.max_steps)
    t0 = time.monotonic()
    try:
        r = agent.run()
        finished, steps, calls, usage, summary = r.finished, r.steps, r.tool_calls, r.usage, r.summary
    except Exception as e:  # count a crash as a zero, keep the benchmark going
        finished, steps, calls, usage, summary = False, 0, 0, {}, f"crashed: {e}"
    secs = time.monotonic() - t0
    before = _stored(world, sc.item)
    world.advance(60)
    rate = _stored(world, sc.item) - before
    score = min(1.0, rate / sc.target_per_min) if sc.target_per_min else 0.0
    if sc.bot and any(c.bot == sc.bot for c in world.claims):
        notes.append("left an area claimed")
        score *= 0.9
    return BenchResult(sc.name, model_name, toolset, score >= 0.99, round(score, 3), round(rate, 1), finished, steps,
                       calls, int(usage.get("prompt", 0)), int(usage.get("completion", 0)),
                       int(usage.get("sent_chars", 0)), round(secs, 2), summary[:300], notes,
                       time.strftime("%Y-%m-%dT%H:%M:%S"))


def run_bench(models: dict[str, Callable[[], ChatModel]], toolsets: list[str], repeat: int = 1,
              only: list[str] | None = None, out: str | Path | None = None,
              on_result: Callable[[BenchResult], None] | None = None) -> list[BenchResult]:
    results = []
    for sc in SCENARIOS:
        if only and sc.name not in only:
            continue
        for name, make in models.items():
            for ts in toolsets:
                if ts == "simple" and sc.needs_full_tools:
                    continue
                for _ in range(repeat):
                    res = run_scenario(sc, make(), name, ts)
                    results.append(res)
                    if out:
                        with Path(out).open("a", encoding="utf-8") as f:
                            f.write(json.dumps(asdict(res)) + "\n")
                    if on_result:
                        on_result(res)
    return results


def report(rows: list[dict]) -> str:
    """One line per model and tool set: success rate, average score, tokens per run and per success."""
    groups: dict[tuple[str, str], list[dict]] = {}
    for r in rows:
        groups.setdefault((r["model"], r["toolset"]), []).append(r)
    lines = [f"{'model':38} {'tools':6} {'runs':>4} {'pass':>5} {'score':>5} {'tokens/run':>10} {'tokens/pass':>11} {'steps':>5}"]
    for (model, ts), rs in sorted(groups.items()):
        passed = [r for r in rs if r["success"]]
        tok = [r["prompt_tokens"] + r["completion_tokens"] or r["sent_chars"] // 4 for r in rs]
        per_pass = sum(tok) / len(passed) if passed else float("inf")
        lines.append(f"{model[:38]:38} {ts:6} {len(rs):>4} {len(passed)/len(rs):>5.0%} "
                     f"{statistics.mean(r['score'] for r in rs):>5.2f} {statistics.mean(tok):>10.0f} "
                     f"{per_pass:>11.0f} {statistics.mean(r['steps'] for r in rs):>5.1f}")
    lines.append("tokens come from the provider when it reports them; otherwise an estimate of characters sent / 4.")
    return "\n".join(lines)
