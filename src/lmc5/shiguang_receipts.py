"""Local demo receipts. Never store an excerpt, a ticket or a send capability here.

The host owns both files, outside queue restores. Serialize all accesses with
the queue guard. A mismatched pair is isolated, never silently reinitialized.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import hmac
import json
import os
import secrets
import sqlite3

from .shiguang_policy import SealedFile

RETENTION = 7 * 86400
MAX_ENTRIES = 4096


def request_id(ticket):
    return "queue-lab:" + ticket


def payload_hash(source, fact_key, base_id, title, content, thread):
    """Same canonical encoding as write_fact, including no-op decisions."""
    fields = [source.strip(), fact_key.strip(), base_id, title.strip(), content.strip(),
              thread.strip()]
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


def _index(ticket):
    return hashlib.sha256(request_id(ticket).encode()).hexdigest()


class DemoIdentity:
    """A single trusted in-memory receiver lifetime, including its private proof key."""

    def __init__(self, conn):
        self._conn = conn
        self._pid = os.getpid()
        self._key = secrets.token_bytes(32)
        self.identity = secrets.token_hex(16)
        self.generation = secrets.token_hex(16)
        self.revision = secrets.token_hex(16)
        with conn:
            conn.execute("CREATE TABLE demo_generation (id TEXT PRIMARY KEY, revision TEXT)")
            conn.execute("INSERT INTO demo_generation VALUES (?,?)", (self.generation, self.revision))
            conn.execute("CREATE TABLE demo_proofs (request_id TEXT PRIMARY KEY, mac BLOB NOT NULL)")

    def target(self, conn):
        if conn is not self._conn or os.getpid() != self._pid:
            raise ValueError("receiver instance changed")
        rows = conn.execute("SELECT id, revision FROM main.demo_generation LIMIT 2").fetchall()
        if len(rows) != 1 or tuple(rows[0]) != (self.generation, self.revision):
            raise ValueError("receiver generation or revision changed")
        return [self.identity, self.generation]

    def _proof(self, conn, rid, digest, version):
        row = conn.execute(
            "SELECT fact_key, title, content, thread, source, content_hash "
            "FROM main.memories WHERE id=?", (version,)).fetchone()
        if row is None:
            raise ValueError("missing receipt version")
        data = json.dumps([self.target(conn), rid, digest, version, list(row)])
        return hmac.digest(self._key, data.encode(), "sha256")

    def attest(self, conn, rid, digest, version):
        """Called inside the same SQLite transaction as the fact and mapping."""
        if rid.startswith("queue-lab:"):
            mac = self._proof(conn, rid, digest, version)
            conn.execute("INSERT INTO main.demo_proofs VALUES (?,?)", (rid, mac))
        else:
            self.target(conn)
        revision = secrets.token_hex(16)
        conn.execute("UPDATE main.demo_generation SET revision=?", (revision,))
        return revision

    def verify(self, conn, rid, entry):
        # Reject a different receiver before reading its request mapping.
        if entry["target"] != [self.identity, self.generation] or conn.in_transaction:
            return None
        self.target(conn)
        if any(row[2] for row in conn.execute("PRAGMA database_list")):
            return None
        row = conn.execute(
            "SELECT r.payload_hash, r.memory_id, p.mac FROM main.shiguang_requests r "
            "JOIN main.demo_proofs p ON p.request_id=r.request_id WHERE r.request_id=?",
            (rid,)).fetchone()
        if row is None:
            return None
        digest, version, mac = row
        if (digest != entry["payload"] or type(version) is not int or version < 1
                or version != entry.get("version", version) or not isinstance(mac, bytes)):
            return None
        if hmac.compare_digest(mac, self._proof(conn, rid, digest, version)):
            return version
        return None


def verified_version(receiver, ticket, entry):
    try:
        return receiver._demo_identity.verify(receiver.conn, request_id(ticket), entry)
    except (sqlite3.Error, ValueError, TypeError, AttributeError):
        return None


class ReceiptLedger:
    """Independent encrypted snapshot and encrypted random revision witness."""

    def __init__(self, guard_path, box, aad):
        self.data = SealedFile(guard_path.with_suffix(".review-receipts"), box, aad + b"/receipts")
        self.head = SealedFile(guard_path.with_suffix(".review-revision"), box, aad + b"/revision")

    def save(self, entries, *, create=False):
        revision = secrets.token_hex(32)
        self.data.store(dict(revision=revision, entries=entries), create=create)
        self.head.store(revision, create=create)

    def open(self, now):
        snapshot = self.data.load()
        if snapshot["revision"] != self.head.load():
            raise ValueError("receipt revision mismatch; isolate queue")
        return ReceiptSession(self, now, snapshot["entries"])


class ReceiptSession:
    """One lock scope. Reserve before I/O and finalize only after guard publication."""

    def __init__(self, ledger, now, entries):
        self._ledger = ledger
        self._now = now
        self._expired = {k for k, v in entries.items() if v["until"] <= now}
        self._entries = {k: v for k, v in entries.items() if k not in self._expired}
        self._dirty = bool(self._expired)

    def get(self, ticket):
        return self._entries.get(_index(ticket))

    @property
    def full(self):
        return len(self._entries) >= MAX_ENTRIES

    def reserve(self, ticket, target, digest):
        if self.get(ticket) or _index(ticket) in self._expired:
            raise ValueError("request already registered")
        if self.full:
            raise OverflowError("receipt ledger full")
        self._entries[_index(ticket)] = dict(status="pending", target=target, payload=digest,
                                              until=self._now + RETENTION)
        # Both durable files must be published before the receiver can be called.
        self._ledger.save(self._entries)
        self._dirty = False

    def delivered(self, ticket, version):
        self.get(ticket).update(status="delivered", version=version)
        self._dirty = True

    def unsent(self, ticket, *, withdrawn=False):
        # Capacity must never prevent cancellation. At saturation the caller
        # still gets the live result, but a later lookup has no negative proof.
        if (len(self._entries) < MAX_ENTRIES and not self.get(ticket)
                and _index(ticket) not in self._expired):
            self._entries[_index(ticket)] = dict(status="withdrawn" if withdrawn else "not_sent",
                                                  until=self._now + RETENTION)
            self._dirty = True

    def refused(self, ticket):
        # Only a local pre-send stop or a definitive transactional refusal.
        self._entries[_index(ticket)] = dict(status="not_sent", until=self.get(ticket)["until"])
        self._dirty = True

    def flush(self):
        if self._dirty:
            self._ledger.save(self._entries)


# The marker before the call cannot prove entry. Only the opt-in demo receiver
# can acknowledge invocation, before touching its own database.
_invocation = ContextVar("demo_invocation", default=None)


@contextmanager
def record_invocation(request, callback):
    token = _invocation.set((request, callback))
    try:
        yield
    finally:
        _invocation.reset(token)


def entered_receiver(request):
    active = _invocation.get()
    if active is not None and active[0] == request:
        active[1]()
