"""Opt-in offline adapter. Use one private SQLite file per user."""

from __future__ import annotations

import hashlib
import heapq
import json
import re

from .models import MemoryRecord
from .shiguang_receipts import DemoIdentity, entered_receiver, payload_hash
from .store import LIVE_MEMORY_SQL, MemoryStore, _row_to_memory


class FactConflict(ValueError):
    """The request ID is already taken, or another writer got there first."""


# A small, auditable vocabulary. Scores reflect overlap, not semantic certainty.
_GROUPS = (
    ("甜点", "甜食", "点心", "糕点", "甜品"),
    ("购买", "买", "购入"),
    ("单车", "自行车", "脚踏车"),
    ("电影", "影片"),
    ("雨后", "下过雨", "雨停后"),
    ("书店", "书铺"),
    ("照相", "拍照", "摄影"),
)
_NOISE = re.compile(r"叫什么|什么|请问|能否|记得|哪[个位次天里]|[了的呀呢吗啊去在过是和我你他她]")
_HAN = re.compile(r"[\u4e00-\u9fff]+")


def _features(text):
    groups = {i for i, words in enumerate(_GROUPS) if any(w in text for w in words)}
    parts = _HAN.findall(_NOISE.sub(" ", text))
    chars = set("".join(parts))
    pairs = {s[i:i + 2] for s in parts for i in range(len(s) - 1)}
    return groups, chars, pairs


def _overlap(query, text):
    groups, chars, pairs = query
    other_groups, other_chars, other_pairs = _features(text)
    concepts = len(groups & other_groups)
    common = len(chars & other_chars)
    adjacent = len(pairs & other_pairs)
    if not (concepts >= 2 or (concepts and common >= 2) or
            (adjacent and common >= 3 and common * 2 >= len(chars))):
        return 0.0
    return (3 * concepts + common + 2 * adjacent) / (
        3 * len(groups) + len(chars) + 2 * len(pairs)
    )


class ShiguangStore(MemoryStore):
    """Use write_fact for versioned facts. add_memory keeps upstream import semantics."""

    def init(self):
        super().init()
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS shiguang_requests (
                request_id TEXT PRIMARY KEY NOT NULL,
                payload_hash TEXT NOT NULL,
                memory_id INTEGER NOT NULL REFERENCES memories(id)
            )
        """)
        self.conn.commit()
        if str(self.path) == ":memory:" and not hasattr(self, "_demo_identity"):
            self._demo_identity = DemoIdentity(self.conn)

    def _recall_candidates(self, query, limit):
        hits = super()._recall_candidates(query, limit)
        if hits or limit <= 0 or not _HAN.search(query):
            return hits
        features = _features(query)
        # Keep the prototype bounded and feed candidates back through LMC-5's gate.
        rows = self.conn.execute(
            f"SELECT * FROM memories WHERE {LIVE_MEMORY_SQL} ORDER BY id DESC LIMIT 1000"
        )
        scored = ((_overlap(features, row["title"] + " " + row["content"]),
                   row["id"], row) for row in rows)
        return [(_row_to_memory(row), round(score, 3), ["shiguang:zh_overlap"])
                for score, _, row in heapq.nlargest(limit * 5, scored) if score > 0]

    def current_fact(self, fact_key: str) -> MemoryRecord | None:
        """Read the exact version for conflict detection, independent of recall ranking."""
        if not isinstance(fact_key, str) or not fact_key.strip():
            raise ValueError("required fact_key")
        heads = self.conn.execute(
            f"SELECT * FROM memories WHERE fact_key = ? AND {LIVE_MEMORY_SQL} LIMIT 2",
            (fact_key.strip(),),
        ).fetchall()
        if len(heads) > 1:
            raise FactConflict("multiple current rows; manual review required")
        return _row_to_memory(heads[0]) if heads else None

    def write_fact(self, *, request_id: str, source: str, fact_key: str,
                   base_id: int | None, title: str, content: str,
                   thread: str = "other") -> tuple[MemoryRecord, bool]:
        """Compare and append atomically. A retry returns its original row, possibly historical."""
        if hasattr(self, "_demo_identity"):
            entered_receiver(request_id)
        for field in (request_id, source, fact_key, title, content, thread):
            if not isinstance(field, str) or not field.strip():
                raise ValueError("required non-empty string")
        if base_id is not None and (type(base_id) is not int or base_id < 1):
            raise ValueError("invalid base_id")
        request_id, source, fact_key = request_id.strip(), source.strip(), fact_key.strip()
        title, content, thread = title.strip(), content.strip(), thread.strip()
        fingerprint = payload_hash(source, fact_key, base_id, title, content, thread)
        if self.conn.in_transaction:
            raise RuntimeError("write_fact requires its own transaction")
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            prior = self.conn.execute(
                "SELECT * FROM shiguang_requests WHERE request_id = ?", (request_id,)
            ).fetchone()
            if prior:
                if prior["payload_hash"] != fingerprint:
                    raise FactConflict("request_id reused with different data")
                return self.get_memory(prior["memory_id"]), False

            head = self.current_fact(fact_key)
            if (head.id if head else None) != base_id:
                raise FactConflict("stale base_id; fetch the current fact before deciding")
            created = head is None or (
                (head.title, head.content, head.thread) != (title, content, thread)
            )
            if created:
                if head:
                    self.conn.execute("""
                        UPDATE memories SET status='superseded', active_fact=0,
                            updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')
                        WHERE id=?
                    """, (base_id,))
                # A decision has its own identity even if its text recurs later.
                digest = hashlib.sha256(
                    json.dumps(["shiguang-v1", request_id, fingerprint]).encode()
                ).hexdigest()
                cursor = self.conn.execute("""
                    INSERT INTO memories(title,content,thread,fact_key,source,content_hash)
                    VALUES (?,?,?,?,?,?)
                """, (title, content, thread, fact_key, source, digest))
                memory_id = cursor.lastrowid
                self.conn.execute("""
                    INSERT INTO memories_fts(rowid,title,content,thread,category,tags,fact_key)
                    SELECT id,title,content,thread,category,tags_json,fact_key
                    FROM memories WHERE id=?
                """, (memory_id,))
                self._index_memory_entities(self.get_memory(memory_id))
            else:
                memory_id = base_id
            self.conn.execute("INSERT INTO shiguang_requests VALUES (?,?,?)",
                              (request_id, fingerprint, memory_id))
            identity = getattr(self, "_demo_identity", None)
            if identity is not None:
                revision = identity.attest(self.conn, request_id, fingerprint, memory_id)
            record = self.get_memory(memory_id)
        if identity is not None:
            # Pin only committed revisions outside the restorable SQLite image.
            identity.revision = revision
        return record, created
