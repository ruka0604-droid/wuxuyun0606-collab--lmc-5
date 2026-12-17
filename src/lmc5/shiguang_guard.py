"""Host-side checkpoint for the local POSIX review lab. Never back it up with the queue."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
from hashlib import sha256
import hmac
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

    def _preflight(self, epoch):
        # Policy.recover authenticates the epoch and its queue digest first.
        return b"P" + hmac.digest(self._context, b"preflight/" + str(epoch).encode(), "sha256")

    def begin(self, fd, blob, owner, epoch, *, passive):
        """A lookup or send preflight cannot supersede an interrupted operation."""
        stamp = os.pread(fd, 34, 0)
        current = b"C" + sha256(blob).digest()
        remembered = _heads.get(self.identity)
        _heads[self.identity] = None
        interrupted = None
        if stamp == current:
            if owner != self.owner or remembered is None:
                mode = "restart"
            elif remembered != current:
                mode = "rollback"
            else:
                mode = "current"
        elif (hmac.compare_digest(stamp, self._preflight(epoch))
              or hmac.compare_digest(stamp, self._preflight(epoch - 1))):
            # Failure before commit, or after commit + policy but before publish.
            mode = "preflight"
        elif stamp[:1] == b"D" and len(stamp) == 33:
            mode, interrupted = "interrupted", stamp[1:]
        else:
            mode = "rollback"

        if mode == "rollback":
            self.invalidate(fd)
        elif not passive:
            # An interrupted mutation may have been a withdrawal.
            _stamp(fd, b"D" + bytes(32))
        elif mode != "interrupted":
            _stamp(fd, self._preflight(epoch))
        # Leave earlier D evidence intact across repeated failed recovery.
        return mode, interrupted

    @staticmethod
    def invalidate(fd):
        _stamp(fd, b"X" + bytes(32))

    @staticmethod
    def dispatch(fd, ticket):
        # Only after durable reservation, before crossing the receiver boundary.
        _stamp(fd, b"D" + sha256(ticket.encode()).digest())

    def publish(self, fd, blob):
        # This must follow, never precede, a successful SQLite commit.
        current = b"C" + sha256(blob).digest()
        _stamp(fd, current)
        _heads[self.identity] = current
