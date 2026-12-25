# sfagent

The outside-the-game half of the bot. The SML mod in this repo runs an MCP
server inside Satisfactory; `sfagent` is the Python side that will plan and act
through it with any LLM (via LiteLLM: Claude, OpenAI, Gemini, OpenRouter,
Ollama, LM Studio, vLLM).

Built so far: the **knowledge store**, which turns Satisfactory videos you pick
into reviewed build recipes the agent can look up. See
[../docs/YOUTUBE_LEARNING.md](../docs/YOUTUBE_LEARNING.md).

Not built yet: the MCP client and the observe, plan, act loop (milestone 1).

```bash
cd agent
python -m pip install -e '.[dev]'
export SFAGENT_MODEL=anthropic/<model>   # or openai/<model>, ollama/<model>, ...
sfagent-kb add https://www.youtube.com/watch?v=<id> --transcript saved.txt --title "Video title"
sfagent-kb list --status unreviewed
sfagent-kb approve 1
sfagent-kb search "iron plate early game"
python -m pytest
```

