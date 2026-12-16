"""Offline encrypted snapshots for small Shiguang databases (POSIX, Python 3.11+)."""

import argparse
import ctypes
import errno
from contextlib import closing
from getpass import getpass, GetPassWarning
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import warnings

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from .shiguang_service import (
    DATABASE, KEY_FILE, STAGING_PREFIX, LocalClients, _create_credentials, _private,
)

MAGIC = b"SGBAK\x01"
HEADER = len(MAGIC) + 16 + 12
LIMIT = 64 * 1024 * 1024


def _cipher(password, salt):
    if len(password) < 12:
        raise ValueError("Use at least 12 characters")
    kdf = Scrypt(salt=salt, length=32, n=2**17, r=8, p=1)
    return AESGCM(kdf.derive(password.encode("utf-8")))


class IndexMismatch(ValueError):
    """A snapshot cannot be trusted for full-text retrieval."""


def _check_indexes(db):
    # Only run on private in-memory copies. FTS5's special INSERT checks
    # postings against its own content, not against our application tables.
    try:
        with db:
            db.execute("INSERT INTO memories_fts(memories_fts) VALUES('integrity-check')")
            db.execute("INSERT INTO events_fts(events_fts) VALUES('integrity-check')")
        # Both sides have unique IDs. Equal counts plus a match for each
        # indexed row prove coverage, including superseded versions.
        mismatch = db.execute("""
            SELECT (SELECT count(*) FROM memories) != (SELECT count(*) FROM memories_fts)
                OR (SELECT count(*) FROM events) != (SELECT count(*) FROM events_fts)
                OR EXISTS (
                    SELECT 1 FROM memories_fts f LEFT JOIN memories m ON m.id=f.rowid
                    WHERE m.id IS NULL OR f.title IS NOT m.title OR f.content IS NOT m.content
                       OR f.thread IS NOT m.thread OR f.category IS NOT m.category
                       OR f.tags IS NOT m.tags_json OR f.fact_key IS NOT coalesce(m.fact_key, '')
                )
                OR EXISTS (
                    SELECT 1 FROM events_fts f LEFT JOIN events e ON e.id=f.rowid
                    WHERE e.id IS NULL OR f.content IS NOT e.content OR f.channel IS NOT e.channel
                       OR f.role IS NOT e.role OR f.metadata IS NOT e.metadata_json
                )
        """).fetchone()[0]
    except sqlite3.DatabaseError as exc:
        raise IndexMismatch("Full-text index check failed") from exc
    if mismatch:
        raise IndexMismatch("Full-text index differs from source rows")


def _check(db):
    if (db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
            or db.execute("PRAGMA foreign_key_check").fetchone()):
        raise ValueError("Database integrity failure")
    db.execute("SELECT request_id,payload_hash,memory_id FROM shiguang_requests LIMIT 0")
    _check_indexes(db)
    if db.execute("""
        SELECT fact_key FROM memories WHERE fact_key IS NOT NULL
        AND status='current' AND active_fact=1 GROUP BY fact_key HAVING count(*)>1
    """).fetchone():
        raise ValueError("Ambiguous current versions")
    return db.execute("""
        SELECT count(*), count(*) FILTER (WHERE status='superseded') FROM memories
    """).fetchone()


def _inspect(raw):
    with closing(sqlite3.connect(":memory:")) as db:
        db.deserialize(raw)
        return _check(db)


class DurabilityError(OSError):
    """The complete destination exists but its parent sync failed."""


def _sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _sync_parent(path):
    try:
        _sync_dir(path.parent)
    except OSError as exc:
        raise DurabilityError("Published but directory sync failed. Verify before use.") from exc


def _rename_exclusive(stage, target):
    # Plain os.rename can overwrite an empty directory created by another writer.
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        rename = libc.renameat2
        rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int,
                           ctypes.c_char_p, ctypes.c_uint]
        # AT_FDCWD, RENAME_NOREPLACE
        rc = rename(-100, os.fsencode(stage), -100, os.fsencode(target), 1)
    elif sys.platform == "darwin" and hasattr(libc, "renamex_np"):
        rename = libc.renamex_np
        rename.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
        rc = rename(os.fsencode(stage), os.fsencode(target), 4)  # RENAME_EXCL
    else:
        raise OSError(errno.ENOTSUP, "Exclusive directory rename unavailable")
    if rc:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def _publish(path, data):
    # A hard link publishes a complete file and fails if any destination exists.
    with tempfile.NamedTemporaryFile(dir=path.parent) as tmp:
        tmp.write(data)
        tmp.flush()
        os.fsync(tmp.fileno())
        os.link(tmp.name, path)


def backup(home, archive, password):
    _private(home, directory=True)
    source = home / DATABASE
    _private(source)
    with closing(sqlite3.connect(source.absolute().as_uri() + "?mode=ro", uri=True)) as db, \
            closing(sqlite3.connect(":memory:")) as snapshot:
        def progress(status, remaining, total):
            if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or total * page > LIMIT:
                raise ValueError("Database busy or too large")

        page = db.execute("PRAGMA page_size").fetchone()[0]
        db.backup(snapshot, pages=128, progress=progress)
        stats = _check(snapshot)
        # Rebuild only the private copy. A WAL header cannot be reopened by deserialize.
        snapshot.execute("VACUUM")
        raw = snapshot.serialize()
    if len(raw) > LIMIT:
        raise ValueError("Snapshot too large")
    if _inspect(raw) != stats:
        raise ValueError("Snapshot mismatch")
    salt, nonce = os.urandom(16), os.urandom(12)
    header = MAGIC + salt + nonce
    payload = header + _cipher(password, salt).encrypt(nonce, raw, header)
    _publish(archive, payload)
    _sync_parent(archive)
    return stats


def recover(archive, password, target=None):
    """Without a target, verify in RAM only. Never merge into an existing home."""
    with archive.open("rb") as f:
        header = f.read(HEADER)
        data = f.read(LIMIT + 17)
    if (len(header) != HEADER or not header.startswith(MAGIC)
            or not 16 < len(data) <= LIMIT + 16):
        raise ValueError("Invalid archive")
    cipher = _cipher(password, header[len(MAGIC):-12])
    raw = cipher.decrypt(header[-12:], data, header)
    stats = _inspect(raw)
    if target is not None:
        if "\x00" in os.fspath(target) or target.name.startswith(STAGING_PREFIX):
            raise ValueError("Reserved restore directory")
        if os.path.lexists(target):
            raise FileExistsError("Destination already exists")
        # A private sibling keeps the rename on the same filesystem. Never
        # delete a published destination, including on a parent fsync failure.
        stage = Path(tempfile.mkdtemp(dir=target.parent, prefix=STAGING_PREFIX))
        try:
            _publish(stage / DATABASE, raw)
            with (stage / DATABASE).open("rb") as restored:
                if restored.read(LIMIT + 1) != raw:
                    raise ValueError("Restored file mismatch")
            _create_credentials(stage / KEY_FILE)
            with (stage / KEY_FILE).open("rb") as credentials:
                os.fsync(credentials.fileno())
            LocalClients.validate(stage)
            _sync_dir(stage)
            _rename_exclusive(stage, target)
        except BaseException:
            if stage.exists():
                shutil.rmtree(stage)
            raise
        _sync_parent(target)
    return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("backup", "verify", "restore"):
        sub = commands.add_parser(command)
        sub.add_argument("archive", type=Path)
        if command != "verify":
            sub.add_argument("home", type=Path)
    args = parser.parse_args()
    if os.name != "posix" or not hasattr(sqlite3.Connection, "deserialize"):
        parser.error("Requires POSIX and SQLite serialization support")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            password = getpass("Backup passphrase: ")
            if args.command == "backup":
                if password != getpass("Confirm passphrase: "):
                    parser.error("Passphrases differ")
                stats = backup(args.home, args.archive, password)
            else:
                stats = recover(args.archive, password, getattr(args, "home", None))
    except (GetPassWarning, EOFError):
        parser.error("A private interactive terminal is required")
    except FileExistsError:
        parser.error("Destination exists. Choose a new path.")
    except InvalidTag:
        parser.error("Wrong passphrase or damaged archive")
    except DurabilityError:
        parser.error("Destination published but sync failed. Verify it before use. Do not overwrite.")
    except OSError as exc:
        if exc.errno in (errno.ENOSPC, errno.EDQUOT):
            parser.error("Storage full. Keep the original, free space and retry with a new path.")
        if exc.errno in (errno.ENOTSUP, errno.ENOSYS):
            parser.error("Exclusive publication unavailable. Retry on a supported filesystem.")
        parser.error("Check paths and permissions. Preserve the original and retry with a new path.")
    except IndexMismatch:
        parser.error("Full-text index check failed. Keep the original. Inspect a private copy.")
    except (ValueError, sqlite3.Error):
        parser.error("Check paths, permissions, passphrase length, size and database integrity")
    print(f"{args.command} OK: rows={stats[0]}, superseded={stats[1]}")


if __name__ == "__main__":
    main()
