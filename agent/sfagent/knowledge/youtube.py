"""Getting video content without scraping or downloading from YouTube.

Two supported sources:
  * a transcript text file the user saved from YouTube's own "Show transcript" panel
  * Google's Gemini API, which accepts a public YouTube URL directly (optional)

See docs/YOUTUBE_LEARNING.md for why this tool never scrapes or downloads videos.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from urllib.parse import parse_qs, urlparse

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_TS_RE = re.compile(r"^\s*(\d{1,2}:)?\d{1,2}:\d{2}\s*$")
# Newer copies glue the timestamp, its spoken form and the caption together on one line:
# "1:071 minute, 7 secondsRocky Desert would be..." -> ("1:07", "Rocky Desert would be...").
_GLUED_RE = re.compile(r"^((?:\d{1,2}:)?\d{1,2}:\d{2})"
                       r"((?:\d+ hours?,? ?)?(?:\d+ minutes?,? ?)?(?:\d+ seconds?)?)(.*)$")


def _split_glued(line: str) -> tuple[str, str] | None:
    m = _GLUED_RE.match(line)
    if not m or not m.group(2):
        return None
    parts = [int(x) for x in m.group(1).split(":")]
    secs = sum(v * 60 ** k for k, v in enumerate(reversed(parts)))
    spoken = {u: int(n) for n, u in re.findall(r"(\d+) (hour|minute|second)", m.group(2))}
    if spoken.get("hour", 0) * 3600 + spoken.get("minute", 0) * 60 + spoken.get("second", 0) != secs:
        return None
    return m.group(1), m.group(3).strip()


def video_id(url_or_id: str) -> str:
    """Return the 11-character video id from a YouTube URL or bare id. Raises ValueError."""
    s = url_or_id.strip()
    if _ID_RE.match(s):
        return s
    u = urlparse(s)
    host = (u.hostname or "").lower()
    if host.endswith("youtu.be"):
        cand = u.path.lstrip("/").split("/")[0]
    elif host.endswith("youtube.com"):
        if u.path == "/watch":
            cand = (parse_qs(u.query).get("v") or [""])[0]
        else:
            parts = [p for p in u.path.split("/") if p]
            cand = parts[1] if len(parts) >= 2 and parts[0] in ("shorts", "embed", "live", "v") else ""
    else:
        cand = ""
    if not _ID_RE.match(cand):
        raise ValueError(f"not a YouTube video URL or id: {url_or_id!r}")
    return cand


def canonical_url(vid: str) -> str:
    return f"https://www.youtube.com/watch?v={vid}"


def load_transcript_file(path: str | Path) -> list[tuple[str, str]]:
    """Parse text copied from YouTube's transcript panel into (timestamp, text) pairs.

    The panel copies as alternating lines: a timestamp line ("1:23") then caption text.
    Lines without a preceding timestamp attach to the previous segment.
    """
    segments: list[tuple[str, str]] = []
    current_ts = ""
    for raw in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line:
            continue
        if _TS_RE.match(line):
            current_ts = line
            continue
        glued = _split_glued(line)
        if glued:
            current_ts, line = glued
            if not line:
                continue
        if re.match(r"^Chapter \d+: ", line):  # chapter headings stay on their own line
            segments.append(("", line))
            continue
        line = re.sub(r"\s*Sync to video time$", "", line)
        if segments and segments[-1][0] == current_ts:
            segments[-1] = (current_ts, segments[-1][1] + " " + line)
        else:
            segments.append((current_ts, line))
    return segments


def transcript_to_text(segments: list[tuple[str, str]]) -> str:
    return "\n".join(f"[{ts}] {txt}" if ts else txt for ts, txt in segments)


def describe_with_gemini(vid: str, prompt: str, model: str | None = None) -> str:
    """Ask Gemini to watch a public YouTube video and answer `prompt`.

    Uses Google's documented Interactions API request shape for YouTube URLs.
    Needs GEMINI_API_KEY and the google-genai package. Not yet run end to end.
    """
    try:
        from google import genai  # type: ignore
    except ImportError as e:  # pragma: no cover
        raise RuntimeError("pip install google-genai to use Gemini video ingestion") from e
    model = model or os.environ.get("SFAGENT_GEMINI_MODEL")
    if not model:
        raise RuntimeError("set SFAGENT_GEMINI_MODEL to a Gemini model that supports video")
    client = genai.Client()
    interaction = client.interactions.create(
        model=model,
        input=[
            {"type": "text", "text": prompt},
            {"type": "video", "uri": canonical_url(vid)},
        ],
    )
    # The SDK's response shape may change while the feature is in preview.
    text = getattr(interaction, "output_text", None) or getattr(interaction, "text", None)
    if not text:
        raise RuntimeError("Gemini returned no text; check the SDK version")
    return str(text)
