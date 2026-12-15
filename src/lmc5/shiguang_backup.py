"""Offline encrypted snapshots for small Shiguang databases (POSIX, Python 3.11+)."""

import argparse
from contextlib import closing
from getpass import getpass, GetPassWarning
import os
from pathlib import Path
import sqlite3
import tempfile
import warnings

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from .shiguang_service import DATABASE, KEY_FILE, _create_credentials, _private

MAGIC = b"SGBAK\x01"
HEADER = len(MAGIC) + 16 + 12
LIMIT = 64 * 1024 * 1024


def _cipher(password, salt):
    if len(password) < 12:
        raise ValueError("Use at least 12 characters")
    kdf = Scrypt(salt=salt, length=32, n=2**17, r=8, p=1)
    return AESGCM(kdf.derive(password.encode("utf-8")))


def _check(db):
    if (db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
            or db.execute("PRAGMA foreign_key_check").fetchone()):
        raise ValueError("Database integrity failure")
    db.execute("SELECT request_id,payload_hash,memory_id FROM shiguang_requests LIMIT 0")
    db.execute("SELECT rowid FROM memories_fts LIMIT 0")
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
        target.mkdir(mode=0o700)
        _publish(target / DATABASE, raw)
        with (target / DATABASE).open("rb") as restored:
            if restored.read(LIMIT + 1) != raw:
                raise ValueError("Restored file mismatch")
        _create_credentials(target / KEY_FILE)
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
    except (OSError, ValueError, sqlite3.Error):
        parser.error("Check paths, permissions, passphrase length, size and database integrity")
    print(f"{args.command} OK: rows={stats[0]}, superseded={stats[1]}")


if __name__ == "__main__":
    main()
