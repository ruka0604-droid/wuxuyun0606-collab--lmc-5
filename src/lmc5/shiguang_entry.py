"""One trusted host per private review lab. All methods require its guard lock.

Only the host owns this directory. Exclude it from queue and policy restores.
The host must be able to withdraw the positive permit before accepting input.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
import hmac
import json
import os
import secrets
import stat

from .shiguang_policy import SealedFile

MAX_EVENTS = 8192
MAX_PENDING = 256
POLICY_VERSION = 1


class EntryIsolated(ValueError):
    """No authority to edit or claim. Never auto-recreate the host witness."""


@dataclass(frozen=True)
class Admission:
    action: str
    event: str = field(repr=False)
    revision: str = field(default="", repr=False)
    view: str = field(default="", repr=False)
    owner: str = field(default="", repr=False)


@dataclass(frozen=True)
class DeliveryState:
    phase: str
    receipt: str
    version: int | None = None


def _digest(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return sha256(encoded).hexdigest()


def overlaps(a, b):
    return a is None or b is None or a == b


def frozen(host, slot):
    return any(overlaps(r["slot"], slot) for r in host["pending"].values())


def view(host, state, slot):
    """Other topics and unrelated queue maintenance cannot invalidate a parse."""
    def relevant(rows):
        return {k: v for k, v in rows.items() if overlaps(slot, v["slot"])}

    return _digest([
        POLICY_VERSION, host["generation"], relevant(host["pending"]),
        relevant(state["items"]), relevant(state["waiting"]),
        [s for s in state["muted"] if overlaps(slot, s)],
        [s for s in state["barrier"] if overlaps(slot, s)],
        {s: v for s, v in state["sequence"].items() if overlaps(slot, s)},
        host["changes"] if slot is None else host["changes"].get(slot),
        host["global_change"],
    ])


class EntryGate:
    def __init__(self, root, box, aad, key):
        self.root = root
        self._key = hmac.digest(key, aad + b"/entry-index", "sha256")
        self.live = SealedFile(root / "available", box, aad + b"/entry")
        self.permit = root / "permit"

    def digest(self, *fields):
        return hmac.digest(self._key, json.dumps(fields).encode(), "sha256").hex()

    def _sync(self):
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def create(self, blob, now):
        self.root.mkdir(mode=0o700)
        permit = secrets.token_bytes(32)
        self.live.store(dict(epoch=0, digest=sha256(blob).hexdigest(), floor=now,
                             permit=permit.hex(),
                             generation=secrets.token_hex(16), pending={}, done={},
                             changes={}, global_change=0, calls={}, unclaimed={}), create=True)

        fd = os.open(self.permit, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            self._issue(fd, permit)
        finally:
            os.close(fd)
        self._sync()
        fd = os.open(self.root.parent, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    @staticmethod
    def _issue(fd, permit):
        if os.pwrite(fd, permit, 0) != len(permit):
            raise OSError("incomplete host permit")
        os.fsync(fd)

    def _open_permit(self, access):
        fd = os.open(self.permit, access | os.O_NOFOLLOW | os.O_NONBLOCK)
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600):
            os.close(fd)
            raise PermissionError("private host permit required")
        return fd

    def load(self, *, admitting=False):
        try:
            info = self.root.lstat()
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077):
                raise PermissionError("private entry host required")
            fd = self._open_permit(os.O_RDWR if admitting else os.O_RDONLY)
            try:
                permit = os.pread(fd, 33, 0)
                if admitting:
                    # Revoke the pre-issued capability BEFORE opening SQLite or
                    # allocating storage. No error handler is needed to stop sends.
                    os.ftruncate(fd, 0)
                    os.fsync(fd)
            finally:
                os.close(fd)
            if len(permit) != 32:
                raise EntryIsolated("no host permit; isolate queue")
            host = self.live.load()
            if not hmac.compare_digest(host["permit"], permit.hex()):
                raise EntryIsolated("stale host permit; isolate queue")
            return host
        except (OSError, ValueError) as exc:
            raise EntryIsolated("entry witness unavailable; isolate queue") from exc

    @staticmethod
    def verify(host, policy):
        if host["epoch"] != policy["epoch"] or host["digest"] != policy["digest"]:
            raise EntryIsolated("host generation mismatch; isolate queue")

    def publish_admission(self, host):
        permit = secrets.token_bytes(32)
        host["permit"] = permit.hex()
        self.live.store(host)
        fd = self._open_permit(os.O_WRONLY)
        try:
            self._issue(fd, permit)
        finally:
            os.close(fd)

    def checkpoint(self, host, state, fresh):
        host.update(epoch=state["epoch"], digest=sha256(fresh).hexdigest(),
                    floor=max(state["now"], host["floor"]))
        host["unclaimed"] = {self.digest(t): p["expires"] for t, p in state["items"].items()
                             if not p["uncertain"]}
        host["calls"] = {k: v for k, v in host["calls"].items()
                         if v["until"] > host["floor"]}
        self.publish_admission(host)

    @staticmethod
    def changed(host, slot):
        if slot is None:
            host["global_change"] += 1
        else:
            host["changes"][slot] = host["changes"].get(slot, 0) + 1

    def register(self, host, state, owner, event, digest, slot, sequence):
        """Only bind previously missing metadata. Never reuse a completed identity."""
        original = event
        done = host["done"].get(event)
        if done:
            if done["digest"] == digest and done["slot"] == slot:
                if done["outcome"] in ("skip", "block"):
                    return Admission(done["outcome"], event)
                return Admission("replay", event)
            if done["slot"] != slot or done["outcome"] not in ("review", "duplicate"):
                return Admission("conflict", event)
            # A reused ID cannot supply another candidate or hide a correction.
            # Quarantine the variant as a separate, restrictive-only operation.
            event = self.digest("variant", event, digest)
            if event in host["done"]:
                return Admission("replay", event)
        row = host["pending"].get(event)
        if row is None:
            # A prior ordered batch owns its positions. An in-flight competing
            # envelope may freeze delivery, but cannot reserve a waiter's number.
            batch = any(item["slot"] == slot for item in state["waiting"].values())
            if not batch and slot is not None and sequence is not None and any(
                    item["slot"] == slot and item["sequence"] == sequence
                    for item in host["pending"].values()):
                return Admission("conflict", event)
            if (len(host["pending"]) >= MAX_PENDING
                    or len(host["done"]) + len(host["pending"]) >= MAX_EVENTS):
                raise OverflowError("entry limit reached; isolate queue")
            row = dict(digest=digest, slot=slot, sequence=sequence, revision=secrets.token_hex(16))
            if original != event:
                row["collision"] = original
            host["pending"][event] = row
            self.changed(host, slot)
        else:
            if (row["digest"] != digest or row["slot"] not in (None, slot)
                    or row["sequence"] not in (None, sequence)):
                return Admission("conflict", event)
            if row.get("needs_order") and sequence is None:
                return Admission("pause", event)
            if (slot, sequence) != (row["slot"], row["sequence"]):
                if sequence is not None and sequence <= state["sequence"].get(slot, 0):
                    return Admission("stale", event)
                if sequence is not None and any(
                        item is not row and item["slot"] == slot and item["sequence"] == sequence
                        for item in host["pending"].values()):
                    return Admission("conflict", event)
                self.changed(host, row["slot"])
                row.update(slot=slot, sequence=sequence, revision=secrets.token_hex(16))
                self.changed(host, slot)
        action = "conflict" if original != event else "accepted"
        return Admission(action, event, row["revision"], view(host, state, slot), owner)

    @staticmethod
    def refresh_ordering(host, state, token, owner, slot):
        # Allow a NEW parse of the identical waiting event while competing
        # binders register. Never reuse the old parse or release a live grant.
        row = host["pending"].get(token.event)
        if (row and "collision" not in row and token.owner == owner
                and token.revision == row["revision"]
                and not any(p["ready"] and p["slot"] == slot for p in state["items"].values())):
            return Admission("accepted", token.event, row["revision"], view(host, state, slot), owner)
        return None

    @staticmethod
    def current(host, state, token, owner):
        row = host["pending"].get(token.event)
        return (token.owner == owner and row is not None
                and token.action == ("conflict" if "collision" in row else "accepted")
                and row["revision"] == token.revision
                and token.view == view(host, state, row["slot"]))

    def finish(self, host, event, outcome):
        row = host["pending"].pop(event)
        self.changed(host, row["slot"])
        host["done"][event] = dict(digest=row["digest"], slot=row["slot"],
                                   sequence=row["sequence"], outcome=outcome)
