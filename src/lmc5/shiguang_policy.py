"""Host-owned recovery policy for an isolated queue. Access under the guard lock."""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import stat
import tempfile

# No excerpt, authorisation, ticket or decryption key lives in this file.
_FIELDS = ("muted", "blocked", "sequence", "barrier", "seen", "waiting", "retired")
_LIMIT = 2 ** 21


class SealedFile:
    """Atomic private snapshots. Caller owns the guard lock and AAD domain."""

    def __init__(self, path, box, aad):
        self.path = path
        self._box = box
        self._aad = aad

    def store(self, record, *, create=False):
        raw = json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode()
        if len(raw) + 28 > _LIMIT:
            raise OverflowError("sealed snapshot full")
        nonce = secrets.token_bytes(12)
        sealed = nonce + self._box.encrypt(nonce, raw, self._aad)
        parent = self.path.parent
        fd, name = tempfile.mkstemp(dir=parent, prefix=".review-policy-")
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(sealed)
                stream.flush()
                os.fsync(stream.fileno())
            if create:
                os.link(name, self.path)
                os.unlink(name)
            else:
                os.replace(name, self.path)
            directory = os.open(parent, os.O_DIRECTORY | os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            Path(name).unlink(missing_ok=True)

    def load(self):
        fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or info.st_uid != os.geteuid() or info.st_mode & 0o077):
                raise PermissionError("private snapshot required")
            if not 28 <= info.st_size <= _LIMIT:
                raise ValueError("invalid snapshot size")
            data = stream.read(_LIMIT + 1)
        return json.loads(self._box.decrypt(data[:12], data[12:], self._aad))


class Policy(SealedFile):
    """This private file is outside the queue restore set. Never recreate it on open."""

    def __init__(self, guard_path, box, aad):
        super().__init__(guard_path.with_suffix(".review-policy"), box, aad + b"\0host-policy")

    def save(self, state, blob, *, create=False):
        record = {name: state[name] for name in _FIELDS}
        record.update(epoch=state["epoch"], digest=sha256(blob).hexdigest())
        self.store(record, create=create)

    def recover(self, state, blob):
        """Older database: keep the host policy and drop all old candidates.

        If the host policy itself is behind the DB, the source of truth is
        uncertain. Require host intervention rather than accepting more events.
        """
        record = self.load()
        if record["epoch"] < state["epoch"]:
            raise ValueError("host policy behind database; isolate queue")
        changed = record["digest"] != sha256(blob).hexdigest()
        if changed and record["epoch"] == state["epoch"]:
            raise ValueError("divergent review policy; isolate queue")
        for name in _FIELDS:
            state[name] = record[name]
        state["epoch"] = record["epoch"]
        return changed
