"""Copy the mod's tool list (names, descriptions, input schemas) out of McpTools.cpp.

The pretend game serves these exact schemas, so an agent sees the same tools
it will see in the real game. Re-run after the C++ tool list changes:

    python agent/scripts/extract_tool_schemas.py
"""

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CPP = ROOT / "Source/SatisfactoryMCP/Private/McpTools.cpp"
OUT = ROOT / "agent/sfagent/fakegame/mod_tools.json"


def main() -> int:
    src = CPP.read_text(encoding="utf-8")
    body = src[src.index("FString FMcpTools::GetToolsListJson()"):]
    chunks = re.findall(r'LR"json\((.*?)\)json"', body, flags=re.S)
    text = "".join(chunks)
    # The C++ glues chunks the same way: drop the "]" that ends chunk B before the railroad chunk.
    text = re.sub(r"\]\s*,\s*\{", ",{", text)
    if not text.rstrip().endswith("]"):
        text = text.rstrip() + "]"
    tools = json.loads(text)
    OUT.write_text(json.dumps(tools, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {len(tools)} tools to {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
