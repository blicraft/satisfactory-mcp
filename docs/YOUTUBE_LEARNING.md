# Learning from YouTube videos

Goal: let the bot learn build patterns and strategy from Satisfactory videos
you pick (factory tours, ratio guides, "how to build X" tutorials), so it plans
more like an experienced player.

## What "training" means here

This is **grounding, not model training**. The bot does not change the weights
of whatever LLM you use. Instead, each video is turned into structured notes
(build recipes, rules of thumb, layout tips) that live in a local knowledge
store. When the agent plans, it searches that store and puts the best matches
into the model's prompt, with a citation back to the video and timestamp.

Why this way:

- It works with **any LLM** (Claude, OpenAI, Gemini, a local model) because the
  knowledge is just text in the prompt.
- It is cheap and instant: adding a video takes one extraction pass, not a
  training run.
- It is inspectable: every recipe is a JSON record you can read, fix, approve
  or delete.
- Fine-tuning a model on video content needs far more data, costs real money,
  only works for models you can fine-tune, and raises copyright questions about
  the creators' work. It's a possible later step for a local model, using the
  bot's own successful runs rather than creators' videos.

## Pipeline

```
video URL you pick
   │
   ├─ 1. Get the content (one of three sources, see below)
   │
   ├─ 2. Extract: an LLM turns transcript/video into BuildRecipe and Tip records
   │      (strict JSON schema, each with source video + timestamp)
   │
   ├─ 3. Validate: check item, recipe and building names against the game's
   │      own data (the bridge's list_recipes tool); flag anything unknown
   │
   ├─ 4. Review: records start as "unreviewed"; you approve or edit them
   │
   └─ 5. Store: SQLite with full-text search (later: embeddings)

agent planning step
   └─ search_knowledge("iron plate 60/min early game") → top approved records
      → added to the planner prompt as examples, with citations
```

## Getting the content, within YouTube's terms

YouTube's Terms of Service bar downloading content and accessing the service
by automated means (scrapers, bots) unless YouTube allows it or gives written
permission. So this project does **not** scrape YouTube or download videos.
The supported sources are:

1. **Transcript you save yourself (default).** Open the video, use YouTube's
   own "Show transcript" panel, copy the text, and save it to a `.txt` file.
   `sfagent-kb add <url> --transcript file.txt` reads it. Timestamps in the
   pasted text are kept.
2. **Gemini video understanding (optional).** Google's Gemini API accepts a
   public YouTube URL directly and can describe what's on screen as well as
   what's said, which matters for build videos. It's a Google-provided path, so
   nothing is downloaded or scraped by this tool. At the time of writing the
   feature is in preview, public videos only, with a daily cap on the free
   tier. Needs a Gemini API key. Check Google's current docs before relying on
   it.
3. **Your own videos or files you have rights to.** Recordings of your own
   games, or videos whose creator gave permission, can be processed locally
   (frames + audio transcription) without touching YouTube at all.

Keep the store for your own use. Don't republish transcripts or extracted text
from other creators' videos.

## Record shapes

`BuildRecipe` (see `agent/sfagent/knowledge/schema.py`):

- `title`: "Early-game iron plate line, 60/min"
- `goal_item`, `target_rate_per_min`
- `tier`: milestone tier where it's buildable
- `machines`: list of `{building, recipe, count, clock_speed}`
- `inputs`: raw resources and rates
- `layout_notes`: free text (manifold vs load balancer, floor spacing, belt tier)
- `source`: video id, title, channel, start timestamp
- `status`: `unreviewed` | `approved` | `rejected`

`Tip`: a single rule of thumb ("put the coal generators on their own power
switch") with the same `source` and `status` fields.

## How the agent uses it

- A tool `search_knowledge(query, limit)` returns approved records only, by
  default.
- The planner prompt gets the top matches as "examples from experienced
  players", each with its citation, and is told to adapt them to the actual
  node, terrain and unlocked recipes reported by the game.
- Numbers from videos are never trusted blindly: the deterministic production
  calculator re-derives machine counts from the game's real recipe data.
- After a successful build, the agent can save its own `BuildRecipe` with
  `source = self` so it learns from what actually worked in your world.

## Status in this branch

- `schema.py`, `store.py`, `youtube.py`, `extract.py`, `cli.py`: working
  first cut. Transcript-file ingestion, LLM extraction through LiteLLM (any
  provider), SQLite full-text store, review commands.
- Gemini URL ingestion: written against the documented request shape but not
  run yet.
- Validation against live game data: stub until the bridge is running.
