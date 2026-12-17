"""Host-side checkpoint for the local POSIX review lab. Never back it up with the queue."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
from hashlib import sha256
import os
from pathlib import Path
import secrets
import stat

# Only an uninterrupted host may reuse its approvals. PID separates forked children.
_HOST = secrets.token_hex(16)
_heads = {}


def _stamp(fd, stamp):
    if len(stamp) != 33 or os.pwrite(fd, stamp, 0) != len(stamp):
        raise OSError("incomplete checkpoint")
    os.fsync(fd)


class Checkpoint:
    def __init__(self, folder: Path, context: bytes):
        self._context = sha256(context).digest()
        self.path = folder.with_name("." + folder.name + ".review-guard")

    def create(self, blob):
        fd = os.open(self.path, os.O_EXCL | os.O_CREAT | os.O_RDWR, 0o600)
        try:
            self.publish(fd, blob)
        finally:
            os.close(fd)
        parent = os.open(self.path.parent, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)

    @property
    def identity(self):
        return os.getpid(), str(self.path), self._context

    @property
    def owner(self):
        return _HOST + "." + str(os.getpid())

    @contextmanager
    def locked(self, *, readonly=False):
        try:
            access = os.O_RDONLY if readonly else os.O_RDWR
            fd = os.open(self.path, access | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            if not readonly:
                _heads[self.identity] = None
            raise
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or info.st_uid != os.geteuid() or info.st_mode & 0o077):
                raise PermissionError("private checkpoint required")
            fcntl.flock(fd, fcntl.LOCK_SH if readonly else fcntl.LOCK_EX)
            yield fd
        except BaseException:
            if not readonly:
                _heads[self.identity] = None
            raise
        finally:
            os.close(fd)

    def begin(self, fd, blob, owner, attempted):
        """Mark dirty before consulting the clock, handing off or mutating SQLite."""
        stamp = os.pread(fd, 34, 0)
        current = b"C" + sha256(blob).digest()
        remembered = _heads.get(self.identity)
        _heads[self.identity] = None
        _stamp(fd, b"D" + (sha256(attempted.encode()).digest() if attempted else bytes(32)))
        if stamp != current:
            if stamp[:1] == b"D" and len(stamp) == 33:
                return "interrupted", stamp[1:]
            return "rollback", None
        if owner != self.owner or remembered is None:
            return "restart", None
        if remembered != current:
            return "rollback", None
        return "current", None

    def publish(self, fd, blob):
        # This must follow, never precede, a successful SQLite commit.
        current = b"C" + sha256(blob).digest()
        _stamp(fd, current)
        _heads[self.identity] = current
