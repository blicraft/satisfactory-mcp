"""SQLite knowledge store with full-text search (FTS5).

Kept deliberately simple: one table of JSON records plus an FTS index.
Embeddings can be added later without changing callers.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from .schema import STATUSES, BuildRecipe, Tip, record_from_dict

_SCHEMA = """
CREATE TABLE IF NOT EXISTS records (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    source_ref TEXT NOT NULL,
    body TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS records_fts USING fts5(text, content='');
"""


def _search_text(rec: BuildRecipe | Tip) -> str:
    if isinstance(rec, Tip):
        return f"{rec.topic} {rec.text}"
    machines = " ".join(f"{m.building} {m.recipe}" for m in rec.machines)
    inputs = " ".join(rec.inputs)
    return f"{rec.title} {rec.goal_item} {machines} {inputs} {rec.layout_notes}"


class KnowledgeStore:
    def __init__(self, path: str | Path = "knowledge.sqlite3") -> None:
        self.db = sqlite3.connect(str(path))
        self.db.executescript(_SCHEMA)

    def add(self, rec: BuildRecipe | Tip) -> int:
        cur = self.db.execute(
            "INSERT INTO records(kind, status, source_ref, body) VALUES (?,?,?,?)",
            (rec.kind, rec.status, rec.source.ref, json.dumps(rec.to_dict())),
        )
        rid = cur.lastrowid
        self.db.execute("INSERT INTO records_fts(rowid, text) VALUES (?,?)", (rid, _search_text(rec)))
        self.db.commit()
        return int(rid)

    def get(self, rid: int) -> dict[str, Any] | None:
        row = self.db.execute("SELECT id, status, body FROM records WHERE id=?", (rid,)).fetchone()
        if not row:
            return None
        body = json.loads(row[2])
        body["id"], body["status"] = row[0], row[1]
        return body

    def set_status(self, rid: int, status: str) -> None:
        if status not in STATUSES:
            raise ValueError(f"status must be one of {STATUSES}")
        self.db.execute("UPDATE records SET status=? WHERE id=?", (status, rid))
        self.db.commit()

    def list(self, status: str | None = None) -> list[dict[str, Any]]:
        q = "SELECT id FROM records" + (" WHERE status=?" if status else "") + " ORDER BY id"
        rows = self.db.execute(q, (status,) if status else ()).fetchall()
        return [self.get(r[0]) for r in rows]  # type: ignore[misc]

    def search(self, query: str, limit: int = 5, approved_only: bool = True) -> list[dict[str, Any]]:
        """Full-text search. Words are ORed so partial matches still rank."""
        terms = [t for t in "".join(c if c.isalnum() else " " for c in query).split() if t]
        if not terms:
            return []
        match = " OR ".join(f'"{t}"' for t in terms)
        sql = (
            "SELECT r.id FROM records_fts f JOIN records r ON r.id = f.rowid "
            "WHERE records_fts MATCH ?" + (" AND r.status='approved'" if approved_only else "") +
            " ORDER BY bm25(records_fts) LIMIT ?"
        )
        rows = self.db.execute(sql, (match, limit)).fetchall()
        return [self.get(r[0]) for r in rows]  # type: ignore[misc]

    def add_dict(self, d: dict[str, Any]) -> int:
        return self.add(record_from_dict(d))
