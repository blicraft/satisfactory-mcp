"""sfagent-kb: manage the bot's knowledge store.

  sfagent-kb add <youtube-url> --transcript saved.txt [--title T] [--channel C] [--model M]
  sfagent-kb add <youtube-url> --gemini [--title T] [--model M]
  sfagent-kb list [--status unreviewed|approved|rejected]
  sfagent-kb show <id>
  sfagent-kb approve <id> | reject <id>
  sfagent-kb search "iron plate early game"
"""

from __future__ import annotations

import argparse
import json
import sys

from . import youtube
from .extract import extract_records
from .store import KnowledgeStore

GEMINI_PROMPT = (
    "Watch this Satisfactory video. Write a timestamped description of what is built and said: "
    "buildings, recipes, machine counts, rates, belt tiers and layout choices, as '[MM:SS] text' lines."
)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="sfagent-kb")
    p.add_argument("--db", default="knowledge.sqlite3")
    sub = p.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("add")
    a.add_argument("video")
    g = a.add_mutually_exclusive_group(required=True)
    g.add_argument("--transcript", help="text saved from YouTube's Show transcript panel")
    g.add_argument("--gemini", action="store_true", help="let Gemini watch the public video")
    a.add_argument("--title", default="")
    a.add_argument("--channel", default="")
    a.add_argument("--model", default=None, help="LiteLLM model string for extraction")

    ls = sub.add_parser("list")
    ls.add_argument("--status", default=None)
    for name in ("show", "approve", "reject"):
        sub.add_parser(name).add_argument("id", type=int)
    s = sub.add_parser("search")
    s.add_argument("query")
    s.add_argument("--all", action="store_true", help="include unreviewed records")

    args = p.parse_args(argv)
    store = KnowledgeStore(args.db)

    if args.cmd == "add":
        vid = youtube.video_id(args.video)
        if args.transcript:
            text = youtube.transcript_to_text(youtube.load_transcript_file(args.transcript))
        else:
            text = youtube.describe_with_gemini(vid, GEMINI_PROMPT)
        records, problems = extract_records(
            text, video_ref=vid, video_title=args.title, channel=args.channel, model=args.model
        )
        ids = [store.add(r) for r in records]
        print(f"added {len(ids)} unreviewed records from {vid}: {ids}")
        for pr in problems:
            print(f"warning: {pr}", file=sys.stderr)
        return 0
    if args.cmd == "list":
        for r in store.list(args.status):
            label = r.get("title") or r.get("text", "")[:60]
            print(f"{r['id']:>4}  {r['status']:<10} {r['kind']:<12} {label}")
        return 0
    if args.cmd == "show":
        r = store.get(args.id)
        print(json.dumps(r, indent=2) if r else "not found")
        return 0 if r else 1
    if args.cmd in ("approve", "reject"):
        store.set_status(args.id, "approved" if args.cmd == "approve" else "rejected")
        return 0
    if args.cmd == "search":
        for r in store.search(args.query, approved_only=not args.all):
            print(json.dumps(r))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
