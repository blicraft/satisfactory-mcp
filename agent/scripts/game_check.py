"""Steps of the dev cycle that talk to the real game through the mod (used by scripts/dev_cycle.ps1).

  python scripts/game_check.py TOKEN_FILE save NAME   save the running game and wait until it is written
  python scripts/game_check.py TOKEN_FILE open NAME [SECS]  wait for the mod, load save NAME from the menu,
                                                      and wait until that world is up
  python scripts/game_check.py TOKEN_FILE check       read-only checks (tools, unlocks, inventory, power, To Do)
  python scripts/game_check.py TOKEN_FILE job         the no-model iron ingot line job (builds in the save)

Prints one JSON line with the result. Exit code 0 = ok, 1 = failed, 2 = the mod is not reachable.
The token is read from the file and never printed."""
import json
import os
import sys
import time
import urllib.request

from sfagent.macros import build_production_line
from sfagent.mcp_client import HttpTransport, McpServer

URL = os.environ.get("SFAGENT_GAME_URL", "http://127.0.0.1:8898")
EXPECTED_TOOLS = {"get_progress", "notify_player", "todo", "save_game", "power_check", "build_many"}


def healthy() -> bool:
    try:
        with urllib.request.urlopen(URL + "/health", timeout=3) as r:
            return r.status == 200
    except Exception:
        return False


def connect(token: str):
    srv = McpServer("game", HttpTransport(URL + "/mcp", token)).connect()

    def call(tool, **a):
        r = srv.call(tool, a)
        try:
            return json.loads(r.text)
        except json.JSONDecodeError:
            return {"error": r.text[:300]}
    return srv, call


def out(ok: bool, **info) -> int:
    print(json.dumps({"ok": ok, **info}))
    return 0 if ok else 1


def main() -> int:
    step = sys.argv[2]

    def read_token():
        # Repackaging replaces the mod folder; the mod writes a new token when the game starts.
        try:
            return open(sys.argv[1], encoding="utf-8").read().strip()
        except FileNotFoundError:
            return None

    if step == "open":
        name = sys.argv[3]
        deadline = time.time() + float(sys.argv[4] if len(sys.argv) > 4 else 600)
        asked = False
        while time.time() < deadline:
            token = read_token()
            if token and healthy():
                try:
                    _, call = connect(token)
                    info = call("get_game_info")
                    in_menu = "menu" in str(info.get("mapName", "")).lower()
                    if in_menu and not asked:
                        r = call("load_game", name=name)
                        if "error" in r:
                            return out(False, error=f"load_game: {r['error']}")
                        asked = True
                    elif not in_menu and "error" not in info:
                        p = call("get_progress")
                        if p.get("unlockedBuildings"):
                            return out(True, world=info.get("mapName"), loaded=name if asked else "already loaded")
                except Exception:
                    pass  # the mod restarts its server while the world reloads
            time.sleep(5)
        return out(False, error="the save did not finish loading in time")

    token = read_token()
    if not token or not healthy():
        print(json.dumps({"ok": False, "error": "mod not reachable"}))
        return 2
    srv, call = connect(token)

    if step == "save":
        if "menu" in str(call("get_game_info").get("mapName", "")).lower():
            return out(True, step="save", saved=None, note="at the main menu, nothing to save")
        r = call("save_game", name=sys.argv[3])
        if "error" in r:
            return out(False, step="save", error=r["error"])
        for _ in range(120):
            time.sleep(1)
            if not call("save_game", status=True).get("pending", True):
                return out(True, step="save", saved=sys.argv[3])
        return out(False, step="save", error="save still pending after 2 minutes")

    if step == "check":
        names = {t["name"] for t in srv.tools}
        p = call("get_progress")
        todo = call("todo", mode="list")
        problems = [f"tool missing: {n}" for n in sorted(EXPECTED_TOOLS - names)]
        if "error" in p:
            problems.append(f"get_progress: {p['error']}")
        if "error" in todo:
            problems.append(f"todo: {todo['error']}")
        return out(not problems, step="check", tools=len(names), problems=problems,
                   fairPlay=p.get("fairPlay"), power=p.get("power"),
                   unlocked=len(p.get("unlockedBuildings") or []), inventoryKinds=len(p.get("inventory") or {}),
                   todo=todo.get("list"))

    if step == "job":
        before = call("todo", mode="list").get("list")
        r = build_production_line(call, time.sleep, {"product": "iron ingot"})
        after = call("todo", mode="list").get("list")
        blocked = str(r.get("error", "")).startswith("blocked")
        # A job blocked by fair play is a pass when the player was told and the To Do list answered.
        # Short on materials means the job's buildings must show up on the To Do list.
        listed = bool(after) or not (r.get("needs") or {}).get("missing")
        ok = ("error" not in r) or (blocked and bool(r.get("told")) and listed)
        return out(ok, step="job", result={k: r.get(k) for k in ("error", "needs", "machines", "machinesProducing",
                                                                   "problems") if k in r},
                   todoBefore=before, todoAfter=after)

    return out(False, error=f"unknown step {step!r}")


if __name__ == "__main__":
    sys.exit(main())
