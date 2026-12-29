"""Work with Rusty in Steve's save while he's away (Dec 28, 2026: "work with rusty to build out some basic lines and
do more testing on base building"). Nothing is reloaded: what Rusty builds stays, and the game is saved as
"MCP test_overnight" after each order (Steve's "MCP test_devcycle" is left as he had it).

  python scripts/overnight.py TOKEN_FILE "order 1" ["IF[words]|order 2" ...]   (IF: only if the last reply has words)

Each order is posted in game chat (sender "Claude (for Steve)") and given to an in-process Rusty, like a
player line; Rusty's replies are printed and appended to devcycle/overnight_log.txt. Orders use the no-model
paths (lines, rebuild, slab mode, advice). The token is never printed.
"""
import json
import sys
import time
from pathlib import Path

from game_check import URL, connect, healthy  # same folder
from sfagent.crew import Crew
from sfagent.lines import LineBook
from sfagent.llm import ScriptedChat
from sfagent.mcp_client import HttpTransport, McpServer, ToolRouter
from sfagent.patterns import PatternLibrary

SENDER = "Claude (for Steve)"
LOG = Path(__file__).resolve().parents[2] / "devcycle" / "overnight_log.txt"


def main() -> int:
    token = open(sys.argv[1], encoding="utf-8").read().strip()
    if not healthy():
        print("mod not reachable")
        return 2
    _, call = connect(token)
    router = ToolRouter([McpServer("game", HttpTransport(URL + "/mcp", token)).connect()])
    replies: list[str] = []
    crew = Crew(router, {"Rusty": ScriptedChat(lambda m: (_ for _ in ()).throw(RuntimeError("no model tonight")))},
                patterns=PatternLibrary("patterns"), lines=LineBook("patterns"),
                on_event=lambda e: replies.append(e["text"]) if e.get("event") in ("chat", "status") else None)
    crew.ensure_bots()
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as log:
        last: list[str] = []
        for text in sys.argv[2:]:
            # "IF[expected words]|order": only when Rusty's previous reply says that (never confirm a plan unread;
            # a blind "do it" once took down part of Steve's own line).
            if text.startswith("IF[") and "]|" in text:
                want, text = text[3:].split("]|", 1)
                if not any(want in t for t in last):
                    msg = f"{time.strftime('%H:%M:%S')} SKIPPED {text!r}: previous reply did not mention {want!r}"
                    print(msg, flush=True)
                    log.write(msg + "\n")
                    break
            start = len(replies)
            call("send_chat_message", sender=SENDER, text=text)
            crew.handle({"id": -1, "sender": SENDER, "type": "player", "text": text})
            crew.run_pending()
            last = replies[start:]
            lines = [f"{time.strftime('%H:%M:%S')} > {text}"] + [f"    Rusty: {t}" for t in last]
            print("\n".join(lines), flush=True)
            log.write("\n".join(lines) + "\n")
            s = call("save_game", name="MCP test_overnight")
            for _ in range(60):
                time.sleep(1)
                if not call("save_game", status=True).get("pending", True):
                    break
            if "error" in s:
                print("save failed:", s["error"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
