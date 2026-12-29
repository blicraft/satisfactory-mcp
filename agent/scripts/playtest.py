"""Playtest against the real game (used by scripts/dev_cycle.ps1 -Playtest; see sfagent/playtest.py).

  python scripts/playtest.py TOKEN_FILE OUT_DIR [RESTORE_SAVE] [PRODUCT]   (PRODUCT default "iron ingot")

Plays the player's side with Rusty in the loaded save, writes OUT_DIR/playtest_report.txt and screenshots,
then loads RESTORE_SAVE again so nothing the playtest built stays in Steve's world (the dev cycle saves it
just before). Prints one JSON line: ok, findings, screenshots, report. The token is never printed.
"""
import json
import subprocess
import sys
import time
from pathlib import Path

from game_check import URL, connect, healthy  # same folder
from sfagent.mcp_client import HttpTransport, McpServer, ToolRouter
from sfagent.playtest import Playtest

SHOT_PS = r"""
# Only the Satisfactory window (PrintWindow renders it even when other windows cover it), never the desktop.
Add-Type -AssemblyName System.Drawing
Add-Type @'
using System; using System.Runtime.InteropServices;
public class W { [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr h, IntPtr dc, uint f);
  [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
  public struct RECT { public int L, T, R, B; } }
'@
$p = Get-Process | Where-Object { $_.ProcessName -like "FactoryGame*" -and $_.MainWindowHandle -ne 0 } | Select-Object -First 1
if (-not $p -or [W]::IsIconic($p.MainWindowHandle)) { exit 3 }
$r = New-Object W+RECT; [void][W]::GetWindowRect($p.MainWindowHandle, [ref]$r)
$bmp = New-Object System.Drawing.Bitmap ($r.R - $r.L), ($r.B - $r.T)
$g = [System.Drawing.Graphics]::FromImage($bmp); $dc = $g.GetHdc()
[void][W]::PrintWindow($p.MainWindowHandle, $dc, 2); $g.ReleaseHdc($dc)
$bmp.Save($args[0], [System.Drawing.Imaging.ImageFormat]::Png)
"""


def screenshot(folder: Path):
    def take(name: str):
        path = folder / f"{time.strftime('%H%M%S')}_{name}.png"
        r = subprocess.run(["powershell", "-NoProfile", "-Command", SHOT_PS.replace("$args[0]", f"'{path}'")],
                           capture_output=True, timeout=30)
        return str(path) if r.returncode == 0 and path.exists() else None
    return take


def restore(call, token: str, name: str, timeout: float = 600) -> str | None:
    """Load the save again and wait until its world is up. Returns an error, or None."""
    r = call("load_game", name=name)
    if "error" in r:
        return f"load_game: {r['error']}"
    time.sleep(20)  # the old world keeps answering for a moment
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if healthy():
                _, c = connect(token)
                info = c("get_game_info")
                if "error" not in info and "menu" not in str(info.get("mapName", "")).lower() \
                        and c("get_progress").get("unlockedBuildings"):
                    return None
        except Exception:
            pass  # the mod restarts its server while the world reloads
        time.sleep(5)
    return "the save did not finish loading in time"


def main() -> int:
    token = open(sys.argv[1], encoding="utf-8").read().strip()
    out = Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    restore_name = sys.argv[3] if len(sys.argv) > 3 else None
    product = sys.argv[4] if len(sys.argv) > 4 else "iron ingot"
    if not healthy():
        print(json.dumps({"ok": False, "error": "mod not reachable"}))
        return 2
    _, call = connect(token)
    router = ToolRouter([McpServer("game", HttpTransport(URL + "/mcp", token)).connect()])
    result = Playtest(router, call, out / "state", screenshot=screenshot(out), product=product).run()
    report = out / "playtest_report.txt"
    lines = [f"Playtest {time.strftime('%Y-%m-%d %H:%M')}: {'CLEAN' if result['ok'] else f'{len(result['findings'])} findings'}", ""]
    lines += [f"- {f}" for f in result["findings"]] or ["- no findings"]
    lines += ["", "Session:"] + result["log"] + ["", "Screenshots:"] + [f"- {s}" for s in result["screenshots"]]
    if restore_name:
        err = restore(call, token, restore_name)
        lines += ["", f"Restored '{restore_name}'" if not err else f"RESTORE FAILED: {err}"]
        if err:
            result["findings"].append(f"restore failed: {err}")
    report.write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps({"ok": not result["findings"], "findings": result["findings"], "screenshots": result["screenshots"],
                      "report": str(report)}))
    return 0 if not result["findings"] else 1


if __name__ == "__main__":
    sys.exit(main())
