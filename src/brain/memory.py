"""Organisational memory: plain Markdown files + a disposable SQLite FTS index.

Memory is *the* thing enterprises lose when they switch vendors (each tool
keeps its own opaque memory store). Here memory is git-tracked Markdown under
``.brain/memory/<kind>/`` - reviewable in pull requests, greppable, and
readable by any harness or model. The SQLite index under ``.brain/.index/``
is a cache and is rebuilt automatically.
"""

from __future__ import annotations

import datetime as dt
import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from . import frontmatter, loader
from .model import Memory

KINDS = ("decision", "fact", "runbook", "lesson", "glossary")


@dataclass
class Hit:
    memory: Memory
    score: float


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:60].rstrip("-") or "memory"


class MemoryStore:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.mem_dir = self.root / ".brain" / "memory"
        # BRAIN_INDEX_DIR lets hosted deployments mount the brain read-only.
        index_dir = Path(os.environ["BRAIN_INDEX_DIR"]) if os.environ.get("BRAIN_INDEX_DIR") else self.root / ".brain" / ".index"
        self.index_path = index_dir / "memory.sqlite"
        self._memories: list[Memory] = []
        self._stamp: tuple | None = None

    # ------------------------------------------------------------ loading
    def _fingerprint(self) -> tuple:
        files = sorted(self.mem_dir.rglob("*.md")) if self.mem_dir.is_dir() else []
        return tuple((str(p), p.stat().st_mtime_ns) for p in files)

    def memories(self) -> list[Memory]:
        stamp = self._fingerprint()
        if stamp != self._stamp:
            brain = loader.load(self.root)  # includes memories inherited via extends
            self._memories = [m for m in brain.memories if m.status == "active"]
            self._stamp = stamp
            self._reindex()
        return self._memories

    def _connect(self) -> sqlite3.Connection:
        self.index_path.parent.mkdir(parents=True, exist_ok=True)
        return sqlite3.connect(self.index_path)

    def _reindex(self) -> None:
        try:
            con = self._connect()
        except (sqlite3.Error, OSError):
            self._fts = False
            return
        with con:
            con.execute("DROP TABLE IF EXISTS mem")
            try:
                con.execute("CREATE VIRTUAL TABLE mem USING fts5(idx UNINDEXED, title, kind, tags, body, tokenize='porter unicode61')")
                self._fts = True
            except sqlite3.OperationalError:
                con.execute("CREATE TABLE mem (idx INTEGER, title TEXT, kind TEXT, tags TEXT, body TEXT)")
                self._fts = False
            con.executemany(
                "INSERT INTO mem (idx, title, kind, tags, body) VALUES (?, ?, ?, ?, ?)",
                [(i, m.title, m.kind, " ".join(m.tags), m.body) for i, m in enumerate(self._memories)],
            )
        con.close()

    # ------------------------------------------------------------ query
    def search(self, query: str, limit: int = 5, kind: str | None = None) -> list[Hit]:
        mems = self.memories()
        tokens = [t for t in re.findall(r"[\w-]+", query.lower()) if len(t) > 1]
        if not tokens or not mems:
            return []
        hits: list[Hit] = []
        try:
            con = self._connect()
            if getattr(self, "_fts", False):
                match = " OR ".join('"%s"' % t.replace('"', "") for t in tokens)
                rows = con.execute("SELECT idx, bm25(mem, 0, 5.0, 1.0, 3.0, 1.0) AS s FROM mem WHERE mem MATCH ? ORDER BY s LIMIT ?", (match, limit * 4)).fetchall()
                hits = [Hit(mems[int(i)], -float(s)) for i, s in rows]
            con.close()
        except (sqlite3.Error, OSError):
            hits = []
        if not hits:  # fallback: naive term frequency
            for m in mems:
                text = f"{m.title} {' '.join(m.tags)} {m.body}".lower()
                score = sum(text.count(t) for t in tokens) + 3 * sum(m.title.lower().count(t) for t in tokens)
                if score:
                    hits.append(Hit(m, float(score)))
            hits.sort(key=lambda h: -h.score)
        if kind:
            hits = [h for h in hits if h.memory.kind == kind]
        return hits[:limit]

    # ------------------------------------------------------------ write
    def write(self, title: str, content: str, kind: str = "fact", tags: list[str] | None = None, author: str | None = None, supersedes: str | None = None) -> Path:
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {KINDS}")
        if not title.strip() or not content.strip():
            raise ValueError("title and content are required")
        today = dt.date.today().isoformat()
        folder = self.mem_dir / kind
        folder.mkdir(parents=True, exist_ok=True)
        base = f"{today}-{slugify(title)}"
        path = folder / f"{base}.md"
        n = 2
        while path.exists():
            path = folder / f"{base}-{n}.md"
            n += 1
        meta = {"title": title.strip(), "kind": kind, "tags": tags or [], "created": today, "author": author, "status": "active", "supersedes": supersedes}
        path.write_text(frontmatter.render(meta, content.strip()), encoding="utf-8")
        if supersedes:
            self._mark_superseded(supersedes, path.stem)
        self._stamp = None
        return path

    def _mark_superseded(self, slug: str, by: str) -> None:
        for p in self.mem_dir.rglob(f"{slug}.md"):
            meta, body = frontmatter.parse(p.read_text(encoding="utf-8"))
            meta["status"] = "superseded"
            meta["superseded_by"] = by
            p.write_text(frontmatter.render(meta, body), encoding="utf-8")
