"""Disposable fixtures only. The recovery process receives no source path or client keys."""
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import tempfile

import pytest

if os.name != "posix" or not hasattr(sqlite3.Connection, "deserialize"):
    pytest.skip("Requires POSIX and SQLite serialization", allow_module_level=True)
pytest.importorskip("mcp")
pytest.importorskip("cryptography")
from cryptography.exceptions import InvalidTag

from lmc5.shiguang import ShiguangStore
from lmc5.shiguang_backup import backup, recover
from lmc5.shiguang_service import DATABASE, KEY_FILE, LocalClients, initialize


def rows(store):
    return [list(map(tuple, store.conn.execute(f"SELECT * FROM {table} ORDER BY 1")))
            for table in ("memories", "shiguang_requests")]


def test_lost_computer(tmp_path):
    archive = tmp_path / "only.sgbak"
    password = secrets.token_urlsafe(24)
    with tempfile.TemporaryDirectory(dir=tmp_path) as folder:
        old = Path(folder) / "模拟原机"
        initialize(old)
        clients = LocalClients(old).digests
        with ShiguangStore(old / DATABASE) as db:
            db.conn.execute("PRAGMA journal_mode=WAL")
            db.conn.execute("PRAGMA wal_autocheckpoint=0")
            base = None
            for i, color in enumerate(["青色", "紫色", "青色"]):
                request = dict(source="fixture", title="虚构风筝", content=color,
                               fact_key="kite", base_id=base, request_id=f"fixture-{i}")
                base = db.write_fact(**request)[0].id
            db.write_fact(source="fixture", title="虚构星球", content="星砂岛",
                          fact_key="planet", base_id=None, request_id="fixture-3")
            expected = rows(db)
            assert (old / (DATABASE + "-wal")).stat().st_size > 0
            assert backup(old, archive, password) == (4, 2)
            assert rows(db) == expected
            assert "星砂岛".encode() not in archive.read_bytes()
            assert archive.stat().st_mode & 0o777 == 0o600

    assert not old.exists() and list(tmp_path.iterdir()) == [archive]
    new = tmp_path / "fresh"
    code = """import sys
from pathlib import Path
from lmc5.shiguang_backup import recover
assert recover(Path('only.sgbak'), sys.stdin.read(), Path('fresh')) == (4, 2)
"""
    subprocess.run([sys.executable, "-c", code], cwd=tmp_path, check=True,
                   input=password, text=True, env={"HOME": str(tmp_path),
                   "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")})
    assert set(clients.values()).isdisjoint(LocalClients(new).digests.values())
    with ShiguangStore(new / DATABASE) as db:
        # No init/rebuild before checking the restored index.
        assert db.conn.execute(
            "SELECT count(*) FROM memories_fts WHERE memories_fts MATCH '紫色'"
        ).fetchone()[0] == 1
        assert rows(db) == expected
        assert db.current_fact("kite").id == base
        assert db.current_fact("planet").content == "星砂岛"
        assert db.write_fact(**request)[1] is False
        assert rows(db) == expected
        hits = db.recall_hits("星砂岛", limit=5, trace=False)
        assert [hit.record.fact_key for hit in hits] == ["planet"]


def test_reject_damage_and_overwrite(tmp_path):
    old, out, archive = (tmp_path / name for name in ("old", "new", "copy.sgbak"))
    initialize(old)
    password = secrets.token_urlsafe(24)
    backup(old, archive, password)
    data = archive.read_bytes()
    assert recover(archive, password) == (0, 0)
    with pytest.raises(InvalidTag):
        recover(archive, password + "x", out)
    damaged = tmp_path / "damaged"
    for blob in (data[:-1], data + b"x", data[:30] + bytes([data[30] ^ 1]) + data[31:]):
        damaged.write_bytes(blob)
        with pytest.raises(InvalidTag):
            recover(damaged, password, out)
    assert not out.exists()
    before = {p.name: p.read_bytes() for p in old.iterdir()}
    with pytest.raises(FileExistsError):
        recover(archive, password, old)
    with pytest.raises(FileExistsError):
        backup(old, archive, password)
    assert archive.read_bytes() == data
    assert {p.name: p.read_bytes() for p in old.iterdir()} == before


def test_invalid_request_reference(tmp_path):
    home = tmp_path / "source"
    initialize(home)
    with ShiguangStore(home / DATABASE) as db:
        db.conn.execute("PRAGMA foreign_keys=OFF")
        db.conn.execute("INSERT INTO shiguang_requests VALUES ('fixture-1','bad',987)")
        db.conn.commit()
    dest = tmp_path / "reject.sgbak"
    with pytest.raises(ValueError, match="integrity"):
        backup(home, dest, secrets.token_urlsafe(24))
    assert not dest.exists()


def test_cli_roundtrip(tmp_path, monkeypatch, capsys):
    from lmc5 import shiguang_backup as cli

    old, new, file = (tmp_path / name for name in ("old", "new", "archive"))
    initialize(old)
    password = secrets.token_urlsafe(24)
    monkeypatch.setattr(cli, "getpass", lambda _: password)
    for args in (["backup", file, old], ["verify", file], ["restore", file, new]):
        monkeypatch.setattr(sys, "argv", ["sg", *map(str, args)])
        cli.main()
        result = capsys.readouterr()
        assert result.out == f"{args[0]} OK: rows=0, superseded=0\n"
        assert not result.err
    LocalClients(new)


def indexed_fixture(home):
    initialize(home)
    with ShiguangStore(home / DATABASE) as store:
        base = None
        for i, value in enumerate(("amber", "indigo", "amber")):
            base = store.write_fact(source="fixture", title="虚构灯塔", content=value,
                                    fact_key="lamp", base_id=base,
                                    request_id=f"fixture-{i}")[0].id
        store.log_event(role="user", content="fictional tide", metadata={"test": True})


@pytest.mark.parametrize("damage", [
    "DELETE FROM memories_fts WHERE rowid=2",
    "UPDATE memories_fts SET content='stale' WHERE rowid=3",
    "UPDATE memories_fts SET tags=NULL WHERE rowid=1",
    "INSERT INTO memories_fts(rowid,title) VALUES(99,'extra')",
    "DELETE FROM events_fts",
    "UPDATE events_fts SET metadata='{}'",
    "UPDATE events_fts SET rowid=42",
    "UPDATE memories_fts SET fact_key='other' WHERE rowid=1",
])
def test_index_damage_blocks_backup(tmp_path, damage):
    home, archive = tmp_path / "source", tmp_path / "copy.sgbak"
    indexed_fixture(home)
    with ShiguangStore(home / DATABASE) as store:
        store.conn.executescript(damage)
        assert [r[0] for r in store.conn.execute("PRAGMA integrity_check")] == ["ok"]
    original = (home / DATABASE).read_bytes()
    with pytest.raises(ValueError, match="index"):
        backup(home, archive, secrets.token_urlsafe(24))
    assert not archive.exists()
    assert (home / DATABASE).read_bytes() == original


def test_authenticated_stale_index(tmp_path):
    from lmc5 import shiguang_backup as b

    home, archive = tmp_path / "source", tmp_path / "old.sgbak"
    indexed_fixture(home)
    password = secrets.token_urlsafe(24)
    assert backup(home, archive, password) == (3, 2)
    assert recover(archive, password) == (3, 2)
    # Model an older authenticated archive with a stale historical entry.
    with ShiguangStore(home / DATABASE) as store:
        store.conn.execute("UPDATE memories_fts SET content='amber' WHERE rowid=2")
        store.conn.commit()
        raw = store.conn.serialize()
    salt, nonce = os.urandom(16), os.urandom(12)
    header = b.MAGIC + salt + nonce
    payload = header + b._cipher(password, salt).encrypt(nonce, raw, header)
    stale = tmp_path / "stale.sgbak"
    stale.write_bytes(payload)
    target = tmp_path / "fresh"
    for destination in (None, target):
        with pytest.raises(ValueError, match="index"):
            recover(stale, password, destination)
        assert not target.exists()
        assert stale.read_bytes() == payload
